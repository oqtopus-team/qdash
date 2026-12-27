"""A missing measurement, a measured zero, and an invalid number stay distinct end to end.

``None`` means "not measured", ``0``/``0.0`` is a real measurement, and NaN, infinities,
and bools are never calibration values. These tests pin that contract across the plugin
SDK models, the task result pipeline, stored qubit data, and every metric aggregation, so a
plugin on SDK API 1.x can rely on it.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.common.config.metrics import load_metrics_config, metric_expected_units
from qdash.common.units.metrics import is_compatible_metric_unit, metric_value_in_unit
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import (
    BaseTask,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    PostProcessResult,
    RunResult,
    Unit,
    r2_quality_metrics,
)
from qdash.repository.chip import MongoChipRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.workflow.engine.task.postprocess_policy import (
    R2_PASSED,
    evaluate_r2,
    store_output_parameters,
)
from qdash.workflow.engine.task.result_processor import (
    FidelityValidationError,
    OutputValueValidationError,
    R2ValidationError,
    TaskResultProcessor,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BaseBackend

CONTRACTS = Path(__file__).resolve().parent / "contracts" / "scientific_payloads_v1_0.json"
NON_FINITE = [math.nan, math.inf, -math.inf]
INVALID = [*NON_FINITE, True, False]
SCOPE: dict[str, Any] = {"chip_id": "chip-1", "project_id": "proj-1", "entity_type": "qubit"}


class _ProbeTask(BaseTask):
    """An unregistered task whose ``frequency`` output also publishes under an alias."""

    task_type = "qubit"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "frequency": OutputParameterSpec(
            unit="GHz", publish_targets=("qubit_frequency", "bare_frequency")
        ),
        "t1": OutputParameterSpec(unit="μs"),
    }

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        raise NotImplementedError

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        raise NotImplementedError

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        raise NotImplementedError


def _probe_task() -> _ProbeTask:
    task = _ProbeTask()
    task.name = "CheckProbe"
    return task


def _output(value: Any = None, *, error: Any = None, unit: str = "GHz") -> OutputParameterModel:
    # model_construct stands in for a plugin that set ``.value`` after validation.
    return OutputParameterModel.model_construct(value=value, error=error, unit=unit)


class TestParameterModel:
    @pytest.mark.parametrize("value", [None, 0, 0.0, -0.0, 5.012])
    def test_missing_and_finite_values_are_kept_as_given(self, value: float | None) -> None:
        parameter = ParameterModel(value=value, error=value)

        assert parameter.value == value
        assert parameter.error == value
        assert (parameter.value is None) is (value is None)

    @pytest.mark.parametrize("field", ["value", "error"])
    @pytest.mark.parametrize("number", NON_FINITE)
    def test_non_finite_measurements_are_rejected(self, field: str, number: float) -> None:
        with pytest.raises(ValidationError, match="must be finite"):
            ParameterModel.model_validate({field: number})

    def test_frozen_1_0_payloads_still_load_unchanged(self) -> None:
        contracts = json.loads(CONTRACTS.read_text(encoding="utf-8"))

        output = OutputParameterModel.model_validate(contracts["output_parameter_model"])
        result = PostProcessResult.model_validate(contracts["post_process_result"])

        assert (output.value, output.error, output.unit) == (41.5, 0.8, "μs")
        assert output.calibrated_at == datetime(2026, 1, 15, 9, 30, tzinfo=UTC)
        assert (output.execution_id, output.task_id) == ("20260115-001", "task-2")
        assert (
            result.output_parameters["t1"].model_dump(mode="json")
            == (contracts["post_process_result"]["output_parameters"]["t1"])
        )

    @pytest.mark.parametrize("number", NON_FINITE)
    def test_rejected_result_reads_non_finite_outputs_as_missing(self, number: float) -> None:
        result = PostProcessResult(
            output_parameters={"t1": _output(number, error=number)},
            validation_error="fit did not converge",
        )

        assert result.output_parameters["t1"].value is None
        assert result.output_parameters["t1"].error is None

    @pytest.mark.parametrize("number", NON_FINITE)
    def test_accepted_result_never_carries_a_non_finite_output(self, number: float) -> None:
        with pytest.raises(ValidationError, match="must be finite"):
            PostProcessResult(output_parameters={"t1": _output(number)})


class TestStoredQubitData:
    @pytest.mark.parametrize("number", NON_FINITE)
    def test_non_finite_stored_values_read_as_missing(self, number: float) -> None:
        qubit = QubitModel(
            qid="0",
            data={
                "qubit_frequency": {"value": number, "error": number, "unit": "GHz"},
                "t1": {"value": 0.0, "error": 0, "unit": "μs"},
            },
        )

        assert qubit.data["qubit_frequency"] == {"value": None, "error": None, "unit": "GHz"}
        assert qubit.data["t1"] == {"value": 0.0, "error": 0, "unit": "μs"}
        assert qubit.get_qubit_frequency() is None

    @pytest.mark.parametrize(
        ("record", "expected"),
        [
            ({"value": 0, "unit": "GHz"}, 0.0),
            ({"value": 7.25, "unit": "GHz"}, 7.25),
            ({"value": None}, None),
            ({"value": True}, None),
            ({"value": "7.25"}, None),
            ({}, None),
            (7.25, None),
        ],
    )
    def test_qubit_frequency_distinguishes_zero_from_missing(
        self, record: object, expected: float | None
    ) -> None:
        qubit = QubitModel(qid="0", data={"qubit_frequency": record})

        frequency = qubit.get_qubit_frequency()

        assert frequency == expected
        assert (frequency is None) is (expected is None)

    def test_missing_qubit_frequency_is_none(self) -> None:
        assert QubitModel(qid="0", data={}).get_qubit_frequency() is None


class TestTaskResultValidation:
    @pytest.mark.parametrize("value", [None, 0, 0.0, -1.5])
    def test_missing_and_finite_outputs_pass(self, value: float | None) -> None:
        outputs = {"frequency": _output(value, error=value)}

        assert TaskResultProcessor().validate_output_values(outputs, "CheckProbe") is True

    @pytest.mark.parametrize("field", ["value", "error"])
    @pytest.mark.parametrize("number", INVALID)
    def test_invalid_outputs_are_rejected(self, field: str, number: object) -> None:
        output = _output(value=number) if field == "value" else _output(error=number)
        outputs = {"frequency": output}

        with pytest.raises(OutputValueValidationError, match=f"Output {field} is not a finite"):
            TaskResultProcessor().validate_output_values(outputs, "CheckProbe")

    @pytest.mark.parametrize("r2", INVALID)
    def test_invalid_r2_never_counts_as_a_good_fit(self, r2: float) -> None:
        with pytest.raises(R2ValidationError, match="not finite"):
            TaskResultProcessor().validate_r2({"0": r2}, "0", threshold=0.0)
        assert _probe_task().r2_is_lower_than_threshold(r2) is True

    # quality_metrics refuses a non-finite R², so only a result changed after it was built
    # (here built without validation) can reach the policy with one.
    @pytest.mark.parametrize("r2", NON_FINITE)
    def test_invalid_r2_fails_the_task_with_a_clear_message(self, r2: float) -> None:
        result = PostProcessResult.model_construct(output_parameters={}, quality_metrics={"r2": r2})

        evaluation = evaluate_r2(TaskResultProcessor(), _probe_task(), "0", result)

        assert evaluation.passed is False
        with pytest.raises(ValueError, match="CheckProbe R² value is not finite"):
            evaluation.raise_if_failed()

    def test_missing_r2_is_not_an_invalid_r2(self) -> None:
        processor, task = TaskResultProcessor(), _probe_task()
        without_r2 = PostProcessResult(output_parameters={})

        assert processor.validate_r2({"0": None}, "0") is True
        assert evaluate_r2(processor, task, "0", without_r2) is R2_PASSED
        # A fit without an R² reports no metric rather than an invalid one.
        assert r2_quality_metrics(None) == {}

    # Without the check, Pydantic would store True as 1.0, a perfect fit.
    @pytest.mark.parametrize("flag", [True, False])
    def test_boolean_r2_is_rejected_when_the_result_is_built(self, flag: bool) -> None:
        with pytest.raises(ValidationError, match="not bools"):
            PostProcessResult(output_parameters={}, quality_metrics={"r2": flag})
        assert r2_quality_metrics(flag) == {}

    def test_zero_r2_is_kept(self) -> None:
        result = PostProcessResult(output_parameters={}, quality_metrics=r2_quality_metrics(0.0))

        assert result.quality_metrics == {"r2": 0.0}
        assert type(result.quality_metrics["r2"]) is float

    def test_the_removed_run_result_r2_is_refused(self) -> None:
        with pytest.raises(ValidationError, match=r"RunResult\.r2 was removed"):
            RunResult.model_validate({"raw_result": {}, "r2": {"0": 0.9}})

    def test_boolean_r2_that_bypasses_validation_is_still_rejected(self) -> None:
        result = PostProcessResult.model_construct(
            output_parameters={}, quality_metrics={"r2": True}
        )

        with pytest.raises(R2ValidationError, match="not finite"):
            TaskResultProcessor().validate_r2(
                {"0": result.quality_metrics["r2"]}, "0", threshold=0.0
            )
        assert evaluate_r2(TaskResultProcessor(), _probe_task(), "0", result).passed is False

    @pytest.mark.parametrize("fidelity", [None, 0, 0.0, 0.5, 1, 1.0])
    def test_fidelity_bounds_are_inclusive(self, fidelity: float | None) -> None:
        outputs = {"x90_gate_fidelity": _output(fidelity, unit="")}

        assert TaskResultProcessor().validate_fidelity(outputs, "CheckProbe") is True

    @pytest.mark.parametrize(
        ("fidelity", "message"),
        [
            (-0.0001, "is negative"),
            (1.0001, "exceeds 100%"),
            (math.nan, "is not finite"),
            (math.inf, "is not finite"),
            (True, "is not finite"),
        ],
    )
    def test_fidelity_outside_zero_to_one_is_rejected(self, fidelity: float, message: str) -> None:
        outputs = {"x90_gate_fidelity": _output(fidelity, unit="")}

        with pytest.raises(FidelityValidationError, match=message):
            TaskResultProcessor().validate_fidelity(outputs, "CheckProbe")


class TestStoringOutputs:
    def _store(self, outputs: dict[str, OutputParameterModel]) -> MagicMock:
        state_manager = MagicMock()
        state_manager.get_task.return_value.task_id = "task-42"
        store_output_parameters(
            state_manager=state_manager,
            result_processor=TaskResultProcessor(),
            execution_id="exec-7",
            task=_probe_task(),
            output_parameters=outputs,
            qid="0",
        )
        return state_manager

    def test_measured_zero_is_stored_under_every_publish_target(self) -> None:
        state_manager = self._store({"frequency": _output(0.0, error=0.0), "t1": _output(None)})

        [call] = state_manager.put_output_parameters.call_args_list
        name, stored, task_type, qid = call.args
        assert (name, task_type, qid) == ("CheckProbe", "qubit", "0")
        assert stored["frequency"].value == 0.0
        assert stored["frequency"].error == 0.0
        assert stored["t1"].value is None
        assert {(p.execution_id, p.task_id) for p in stored.values()} == {("exec-7", "task-42")}
        assert call.kwargs["publish_targets"] == {
            "frequency": ("qubit_frequency", "bare_frequency"),
            "t1": ("t1",),
        }

    @pytest.mark.parametrize("number", INVALID)
    def test_invalid_output_stores_nothing(self, number: object) -> None:
        state_manager = MagicMock()

        with pytest.raises(ValueError, match=r"not a finite number for CheckProbe\.t1"):
            store_output_parameters(
                state_manager=state_manager,
                result_processor=TaskResultProcessor(),
                execution_id="exec-7",
                task=_probe_task(),
                output_parameters={"frequency": _output(5.0), "t1": _output(number, unit="μs")},
                qid="0",
            )
        state_manager.get_task.assert_not_called()
        state_manager.put_output_parameters.assert_not_called()

    def test_out_of_range_fidelity_stores_nothing(self) -> None:
        state_manager = MagicMock()

        with pytest.raises(ValueError, match="Fidelity exceeds 100%"):
            store_output_parameters(
                state_manager=state_manager,
                result_processor=TaskResultProcessor(),
                execution_id="exec-7",
                task=_probe_task(),
                output_parameters={"x90_gate_fidelity": _output(1.2, unit="")},
                qid="0",
            )
        state_manager.put_output_parameters.assert_not_called()


class TestMetricUnits:
    @pytest.mark.parametrize("value", [*INVALID, None, "5.0", [5.0]])
    def test_unreadable_metric_values_are_dropped(self, value: object) -> None:
        assert metric_value_in_unit(value, "GHz", Unit.GHz) is None
        assert metric_value_in_unit(value, "GHz", None) is None

    @pytest.mark.parametrize("value", [0, 0.0])
    def test_measured_zero_survives_conversion(self, value: float) -> None:
        assert metric_value_in_unit(value, "MHz", Unit.GHz) == 0.0
        assert metric_value_in_unit(value, "dB", None, expected_unit="dB") == 0.0

    def test_values_convert_to_the_metric_storage_unit(self) -> None:
        assert metric_value_in_unit(-230.0, "MHz", Unit.GHz) == pytest.approx(-0.23)
        assert metric_value_in_unit(-0.23, "s", Unit.GHz) is None

    @pytest.mark.parametrize("unit", [None, "", "  "])
    def test_unitless_frequency_and_time_values_are_never_read_as_the_target(
        self, unit: str | None
    ) -> None:
        # The scale of an unlabeled value is unknown; -0.35953 GHz read as MHz is 1000x off.
        assert metric_value_in_unit(-0.35953, unit, Unit.MHz) is None
        assert metric_value_in_unit(0.99, unit, None) == 0.99

    @pytest.mark.parametrize(
        ("recorded", "expected", "compatible"),
        [
            (None, "dB", True),
            ("", "dB", True),
            ("dB", None, True),
            ("dB", "dB", True),
            ("us", "μs", True),
            ("KHz", "kHz", True),
            ("a.u.", "%", True),
            ("dBm", "mV", False),
            ("dBm", "a.u.", False),
            ("GHz", "dB", False),
            ("GHz", "%", False),
        ],
    )
    def test_metric_unit_compatibility(
        self, recorded: str | None, expected: str | None, compatible: bool
    ) -> None:
        assert is_compatible_metric_unit(recorded, expected) is compatible
        assert (metric_value_in_unit(1.0, recorded, None, expected_unit=expected) is None) is (
            not compatible
        )

    def test_shipped_unitless_metrics_accept_their_recorded_units(self) -> None:
        expected = metric_expected_units(load_metrics_config().coupling_metrics)

        assert expected["classical_xt_leakage_db"] == "dB"
        assert is_compatible_metric_unit("a.u.", expected["bell_state_fidelity"])


def _history_row(seq: int, metric: str, value: object, unit: str | None, qid: str = "0") -> None:
    record: dict[str, Any] = {"value": value, "error": None, "task_id": f"task-{seq}"}
    if unit is not None:
        record["unit"] = unit
    TaskResultHistoryDocument.get_collection().insert_one(
        {
            "project_id": "proj-1",
            "chip_id": "chip-1",
            "username": "test",
            "task_id": f"task-{seq}",
            "execution_id": f"exec-{seq}",
            "name": "CheckProbe",
            "upstream_id": "",
            "status": "completed",
            "message": "",
            "input_parameters": {},
            "output_parameters": {metric: record},
            "output_parameter_names": [metric],
            "note": {},
            "figure_path": [],
            "start_at": datetime(2026, 1, seq, tzinfo=UTC),
            "end_at": None,
            "elapsed_time": None,
            "task_type": "qubit",
            "system_info": SystemInfoModel().model_dump(),
            "qid": qid,
            "tags": [],
        }
    )


@pytest.mark.usefixtures("init_db")
class TestTaskResultHistoryMetrics:
    def _seed_mixed_t1(self) -> None:
        values = [0.0, math.inf, 30.0, math.nan, -math.inf, 10.0, None, [99.0]]
        for seq, value in enumerate(values, start=1):
            _history_row(seq, "t1", value, "μs")

    def test_best_skips_non_finite_values(self) -> None:
        self._seed_mixed_t1()
        repo = MongoTaskResultHistoryRepository()

        best = repo.aggregate_best_metrics(metric_modes={"t1": "maximize"}, **SCOPE)
        worst = repo.aggregate_best_metrics(metric_modes={"t1": "minimize"}, **SCOPE)

        assert (best["t1"]["0"]["value"], best["t1"]["0"]["task_id"]) == (30.0, "task-3")
        assert (worst["t1"]["0"]["value"], worst["t1"]["0"]["task_id"]) == (0.0, "task-1")

    def test_average_pools_only_finite_values(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._seed_mixed_t1()
        pooled: list[float] = []

        def run_until_group(pipeline: list[dict[str, Any]]) -> MagicMock:
            # Mongomock lacks `$stdDevSamp`, so run the stages before `$group` for real.
            group = next(i for i, stage in enumerate(pipeline) if "$group" in stage)
            collection = TaskResultHistoryDocument.get_collection()
            pooled.extend(
                d["metrics"]["v"]["value"] for d in collection.aggregate(pipeline[:group])
            )
            query = MagicMock()
            query.run.return_value = []
            return query

        monkeypatch.setattr(TaskResultHistoryDocument, "aggregate", run_until_group)
        MongoTaskResultHistoryRepository().aggregate_average_metrics(metric_keys={"t1"}, **SCOPE)

        assert sorted(pooled) == [0.0, 10.0, 30.0]

    @pytest.mark.parametrize("number", NON_FINITE)
    def test_latest_non_finite_value_reads_as_missing(self, number: float) -> None:
        _history_row(1, "t1", 25.0, "μs")
        _history_row(2, "t1", number, "μs")

        latest = MongoTaskResultHistoryRepository().aggregate_latest_metrics(
            metric_keys={"t1"}, **SCOPE
        )

        assert latest["t1"] == {}

    def test_latest_measured_zero_is_kept(self) -> None:
        _history_row(1, "t1", 25.0, "μs")
        _history_row(2, "t1", 0, "μs")

        latest = MongoTaskResultHistoryRepository().aggregate_latest_metrics(
            metric_keys={"t1"}, **SCOPE
        )

        assert latest["t1"]["0"]["value"] == 0.0
        assert latest["t1"]["0"]["task_id"] == "task-2"

    def test_records_in_an_incompatible_unit_are_skipped_without_a_target(self) -> None:
        _history_row(1, "leakage", -20.0, "dB", qid="0")
        _history_row(2, "leakage", -5.0, "dBm", qid="1")
        _history_row(3, "leakage", -10.0, None, qid="2")
        repo = MongoTaskResultHistoryRepository()
        expected = {"leakage": "dB"}

        latest = repo.aggregate_latest_metrics(
            metric_keys={"leakage"}, expected_units=expected, **SCOPE
        )
        best = repo.aggregate_best_metrics(
            metric_modes={"leakage": "maximize"}, expected_units=expected, **SCOPE
        )
        unchecked = repo.aggregate_latest_metrics(metric_keys={"leakage"}, **SCOPE)

        for aggregated in (latest, best):
            assert {qid: v["value"] for qid, v in aggregated["leakage"].items()} == {
                "0": -20.0,
                "2": -10.0,
            }
        assert set(unchecked["leakage"]) == {"0", "1", "2"}

    def test_average_skips_buckets_in_an_incompatible_unit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        buckets = [
            {"_id": {"qid": qid, "metric": "leakage", "unit": unit}, "count": 1, "value": value}
            for qid, unit, value in (("0", "dB", -20.0), ("1", "dBm", -5.0), ("2", None, -10.0))
        ]
        query = MagicMock()
        query.run.return_value = buckets
        monkeypatch.setattr(TaskResultHistoryDocument, "aggregate", lambda _pipeline: query)

        average = MongoTaskResultHistoryRepository().aggregate_average_metrics(
            metric_keys={"leakage"}, expected_units={"leakage": "dB"}, **SCOPE
        )

        assert {qid: v["value"] for qid, v in average["leakage"].items()} == {
            "0": -20.0,
            "2": -10.0,
        }

    def test_target_unit_conversion_takes_precedence_over_the_label(self) -> None:
        _history_row(1, "qubit_anharmonicity", -230.0, "MHz")

        latest = MongoTaskResultHistoryRepository().aggregate_latest_metrics(
            metric_keys={"qubit_anharmonicity"},
            target_units={"qubit_anharmonicity": Unit.GHz},
            expected_units={"qubit_anharmonicity": "GHz"},
            **SCOPE,
        )

        assert latest["qubit_anharmonicity"]["0"]["value"] == pytest.approx(-0.23)


def _qubit(qid: str, data: dict[str, Any]) -> None:
    QubitDocument.get_collection().insert_one(
        {
            "project_id": "project-1",
            "username": "admin",
            "qid": qid,
            "chip_id": "64Qv3",
            "status": "pending",
            "data": data,
            "system_info": SystemInfoModel().model_dump(),
        }
    )


@pytest.mark.usefixtures("init_db")
class TestChipMetrics:
    @pytest.fixture(autouse=True)
    def _chip(self, init_db: object) -> None:
        ChipDocument(
            project_id="project-1",
            username="admin",
            chip_id="64Qv3",
            size=64,
            system_info=SystemInfoModel(),
        ).insert()

    def test_summary_average_ignores_non_finite_and_keeps_zero(self) -> None:
        for qid, value in {"0": 0.0, "1": math.nan, "2": 30.0, "3": math.inf, "4": None}.items():
            _qubit(qid, {"t1": {"value": value, "unit": "μs"}})

        summary = MongoChipRepository().aggregate_metrics_summary(
            "project-1", "64Qv3", ["t1", "t2_echo"], target_units={"t1": Unit.us}
        )

        assert summary is not None
        assert summary["qubit_count"] == 5
        assert summary["averages"] == {"t1": pytest.approx(15.0), "t2_echo": None}

    def test_summary_average_skips_incompatible_units_without_a_target(self) -> None:
        _qubit("0", {"leakage": {"value": -20.0, "unit": "dB"}})
        _qubit("1", {"leakage": {"value": -4.0, "unit": "dBm"}})

        summary = MongoChipRepository().aggregate_metrics_summary(
            "project-1", "64Qv3", ["leakage"], expected_units={"leakage": "dB"}
        )

        assert summary is not None
        assert summary["averages"] == {"leakage": -20.0}

    def test_heatmap_reports_invalid_values_as_missing(self) -> None:
        _qubit("0", {"leakage": {"value": 0.0, "unit": "dB"}})
        _qubit("1", {"leakage": {"value": math.nan, "unit": "dB"}})
        _qubit("2", {"leakage": {"value": -3.0, "unit": "dBm"}})
        _qubit("3", {})

        heatmap = MongoChipRepository().aggregate_metric_heatmap(
            "project-1", "64Qv3", "leakage", expected_unit="dB"
        )

        assert heatmap is not None
        assert heatmap["values"] == {"0": 0.0, "1": None, "2": None, "3": None}
