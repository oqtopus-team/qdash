"""Every boundary that can store or publish a measurement refuses an invalid number.

A plugin can build a model from JSON, from Python values, or by changing ``value`` after
validation (``ParameterModel`` does not validate assignment, and ``model_copy`` skips
validation). These tests feed the same invalid inputs through each boundary: the SDK models,
the resolved task inputs, ``PostProcessResult``, the task result processor, ``store_output_parameters``, the
``ResultSaver`` publication boundary, and historical calibration records.
"""

from __future__ import annotations

import math
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import (
    BaseTask,
    BatchRunner,
    InputParameterModel,
    InputParameterSpec,
    OutputParameterModel,
    OutputParameterSpec,
    ParameterModel,
    PostProcessResult,
    RunResult,
)
from qdash.workflow.engine.task.parameter_resolver import TaskParameterResolver
from qdash.workflow.engine.task.postprocess_policy import evaluate_r2, store_output_parameters
from qdash.workflow.engine.task.result_processor import (
    FidelityValidationError,
    OutputValueValidationError,
    R2ValidationError,
    TaskResultProcessor,
    is_invalid_measurement,
)
from qdash.workflow.engine.task.result_saver import ResultSaver

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord

MODELS = [ParameterModel, InputParameterModel, OutputParameterModel]
FIELDS = ["value", "error"]

NON_FINITE_DECIMALS = [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")]
NON_FINITE_STRINGS = ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity", "1e9999", "-1e9999"]
INVALID_INPUTS: list[object] = [
    math.nan,
    math.inf,
    -math.inf,
    *NON_FINITE_STRINGS,
    True,
    False,
    np.nan,
    np.float64(np.inf),
    np.bool_(True),
    np.bool_(False),
    *NON_FINITE_DECIMALS,
    Decimal("1e9999"),
]
VALID_INPUTS: list[tuple[object, float | None]] = [
    (None, None),
    (0, 0),
    (0.0, 0.0),
    (-0.0, -0.0),
    (1.5, 1.5),
    (3, 3),
    ("0", 0.0),
    ("5.25", 5.25),
    ("-1.5e-3", -1.5e-3),
    (np.float64(2.5), 2.5),
    (Decimal("1.5"), 1.5),
]
INVALID_JSON = [
    "NaN",
    "Infinity",
    "-Infinity",
    "1e9999",
    '"NaN"',
    '"inf"',
    '"1e9999"',
    "true",
    "false",
]
# Values that slip past validation by mutation or ``model_construct`` and must still be refused.
UNVALIDATED_INVALID: list[object] = [
    math.nan,
    math.inf,
    -math.inf,
    True,
    np.bool_(True),
    "NaN",
    "0.5",
    "1e9999",
    *NON_FINITE_DECIMALS,
]


def _stable_id(value: object) -> str:
    """A test ID that is identical in every pytest-xdist worker, so collection agrees.

    ``repr`` of an arbitrary object embeds its memory address, which differs per process.
    """
    if value is None or isinstance(value, bool | int | float | str | Decimal | np.generic):
        text = f"{type(value).__name__}:{value!r}"
        return text if len(text) <= 32 else f"{type(value).__name__}:{len(text)}-chars"
    return type(value).__name__


class _ProbeTask(BaseTask):
    task_type = "qubit"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "frequency": OutputParameterSpec(unit="GHz", publish_targets=("qubit_frequency",)),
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


def _mutated(field: str, item: object, how: str) -> OutputParameterModel:
    """A validated output whose ``field`` was set to ``item`` afterward without validation."""
    parameter = OutputParameterModel(value=5.0, error=0.1, unit="GHz")
    if how == "assign":
        setattr(parameter, field, item)
        return parameter
    return parameter.model_copy(update={field: item})


class TestModelInputs:
    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", INVALID_INPUTS, ids=_stable_id)
    def test_invalid_python_input_is_rejected(
        self, model: type[ParameterModel], field: str, item: object
    ) -> None:
        with pytest.raises(ValidationError, match=r"must be finite|not a bool|finite number"):
            model.model_validate({field: item})

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("literal", INVALID_JSON)
    def test_invalid_json_input_is_rejected(
        self, model: type[ParameterModel], field: str, literal: str
    ) -> None:
        with pytest.raises(ValidationError):
            model.model_validate_json(f'{{"{field}": {literal}}}')

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize(("item", "expected"), VALID_INPUTS, ids=_stable_id)
    def test_missing_zero_and_finite_input_is_kept(
        self, model: type[ParameterModel], field: str, item: object, expected: float | None
    ) -> None:
        stored = getattr(model.model_validate({field: item}), field)

        assert stored == expected
        assert (stored is None) is (expected is None)
        assert not isinstance(stored, bool)

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize(("literal", "expected"), [("0", 0), ("0.0", 0.0), ("null", None)])
    def test_json_zero_stays_a_measurement(
        self, model: type[ParameterModel], field: str, literal: str, expected: float | None
    ) -> None:
        stored = getattr(model.model_validate_json(f'{{"{field}": {literal}}}'), field)

        assert stored == expected
        assert (stored is None) is (expected is None)

    def test_an_integer_too_large_for_a_float_is_still_finite(self) -> None:
        assert ParameterModel(value=10**400).value == 10**400

    @pytest.mark.parametrize(
        "item",
        [
            pytest.param("abc", id="letters"),
            pytest.param("", id="empty"),
            pytest.param(object(), id="object"),
        ],
    )
    def test_non_numeric_input_is_rejected(self, item: object) -> None:
        with pytest.raises(ValidationError):
            ParameterModel.model_validate({"value": item})


class TestPostProcessResult:
    @pytest.mark.parametrize("how", ["assign", "copy"])
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize(
        "item",
        [math.nan, math.inf, True, np.bool_(True), "NaN", "1e9999", *NON_FINITE_DECIMALS],
        ids=_stable_id,
    )
    def test_accepted_result_rejects_a_value_changed_after_validation(
        self, how: str, field: str, item: object
    ) -> None:
        with pytest.raises(ValidationError):
            PostProcessResult(output_parameters={"t1": _mutated(field, item, how)})

    @pytest.mark.parametrize("how", ["assign", "copy"])
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", INVALID_INPUTS, ids=_stable_id)
    def test_rejected_result_reads_an_invalid_value_as_missing(
        self, how: str, field: str, item: object
    ) -> None:
        result = PostProcessResult(
            output_parameters={"t1": _mutated(field, item, how)},
            validation_error="fit did not converge",
        )

        output = result.output_parameters["t1"]
        assert getattr(output, field) is None
        other = "error" if field == "value" else "value"
        assert getattr(output, other) == {"value": 5.0, "error": 0.1}[other]

    def test_rejected_result_keeps_a_measured_zero(self) -> None:
        result = PostProcessResult(
            output_parameters={"t1": {"value": 0, "error": 0.0}},
            validation_error="out of range",
        )

        assert result.output_parameters["t1"].value == 0
        assert result.output_parameters["t1"].error == 0.0


# An input changed after its model was validated, as a task's resolve_inputs could leave it.
MUTATED_INPUTS: list[object] = [math.nan, math.inf, True, "inf"]
UNBOUNDED_FREQUENCY = InputParameterSpec.required_database(unit="GHz")


def _mutated_input(item: object) -> InputParameterModel:
    parameter = InputParameterModel(value=5.0, unit="GHz")
    parameter.value = item  # ty: ignore[invalid-assignment]
    return parameter


class _InputProbeTask(_ProbeTask):
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "qubit_frequency": UNBOUNDED_FREQUENCY
    }

    def __init__(self, item: object) -> None:
        super().__init__()
        self.item = item

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        self.input_parameters = {"qubit_frequency": _mutated_input(self.item)}


class _MutatedInputsRunner(BatchRunner):
    def __init__(self, item: object) -> None:
        self.item = item

    @override
    def input_parameters(self, qid: str) -> Mapping[str, InputParameterModel] | None:
        return {"qubit_frequency": _mutated_input(self.item)}

    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        raise NotImplementedError


class TestResolvedInputs:
    """An unbounded input changed after validation never reaches a run or a record."""

    @pytest.mark.parametrize("item", MUTATED_INPUTS, ids=_stable_id)
    def test_an_unbounded_declaration_rejects_the_changed_value(self, item: object) -> None:
        with pytest.raises(ValueError, match="qubit_frequency"):
            UNBOUNDED_FREQUENCY.validate_effective_value(
                "qubit_frequency", _mutated_input(item).value
            )

    @pytest.mark.parametrize("item", MUTATED_INPUTS, ids=_stable_id)
    def test_resolve_inputs_fails_on_an_input_it_changed_after_validation(
        self, item: object
    ) -> None:
        task = _InputProbeTask(item)

        with pytest.raises(ValueError, match="'qubit_frequency' is invalid") as raised:
            TaskParameterResolver.run_resolve_inputs(task, MagicMock(), "0")

        assert "\n" not in str(raised.value)
        assert "value: " in str(raised.value)

    @pytest.mark.parametrize("item", MUTATED_INPUTS, ids=_stable_id)
    def test_effective_input_validation_rejects_a_changed_input(self, item: object) -> None:
        task = _InputProbeTask(item)
        task.input_parameters = {"qubit_frequency": _mutated_input(item)}

        with pytest.raises(ValueError, match="qubit_frequency"):
            TaskParameterResolver.validate_effective_inputs(task)

    @pytest.mark.parametrize("item", MUTATED_INPUTS, ids=_stable_id)
    def test_a_batch_runner_input_changed_after_validation_is_not_recorded(
        self, item: object
    ) -> None:
        state_manager = MagicMock()
        resolver = TaskParameterResolver(state_manager)

        with pytest.raises(ValueError, match="'qubit_frequency' is invalid"):
            resolver.resolve_and_record_batch_run_parameters(
                _InputProbeTask(item), _MutatedInputsRunner(item), MagicMock(), "0"
            )

        state_manager.put_input_parameters.assert_not_called()

    def test_an_undeclared_input_with_a_changed_error_is_rejected(self) -> None:
        task = _InputProbeTask(5.0)
        task.resolve_inputs(MagicMock(), "0")
        extra = InputParameterModel(value=1.0, error=0.1)
        extra.error = math.inf
        task.input_parameters["readout_amplitude"] = extra

        with pytest.raises(ValueError, match="'readout_amplitude' is invalid"):
            TaskParameterResolver.validate_effective_inputs(task)

    def test_a_measured_zero_input_is_still_accepted(self) -> None:
        task = _InputProbeTask(0.0)

        assert TaskParameterResolver.run_resolve_inputs(task, MagicMock(), "0") is True
        TaskParameterResolver.validate_effective_inputs(task)
        assert task.input_parameters["qubit_frequency"].value == 0.0


class TestTaskResultProcessor:
    # Core boundaries take only real numbers, so even a finite Decimal or string is refused.
    @pytest.mark.parametrize("item", [*UNVALIDATED_INVALID, Decimal("1.5")], ids=_stable_id)
    def test_invalid_measurement_detection(self, item: object) -> None:
        assert is_invalid_measurement(item) is True

    @pytest.mark.parametrize(
        "item", [None, 0, 0.0, -0.0, 2.5, 10**400, np.float64(1.0)], ids=_stable_id
    )
    def test_missing_and_finite_measurements_are_valid(self, item: object) -> None:
        assert is_invalid_measurement(item) is False

    @pytest.mark.parametrize("how", ["assign", "copy"])
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", UNVALIDATED_INVALID, ids=_stable_id)
    def test_process_output_parameters_rejects_a_changed_value(
        self, how: str, field: str, item: object
    ) -> None:
        outputs = {"t1": _mutated(field, item, how)}

        with pytest.raises(OutputValueValidationError, match=f"Output {field} is not a finite"):
            TaskResultProcessor().process_output_parameters(outputs, "CheckProbe", "e", "t")
        assert outputs["t1"].execution_id == ""

    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", UNVALIDATED_INVALID, ids=_stable_id)
    def test_validate_output_values_rejects_a_changed_value(self, field: str, item: object) -> None:
        with pytest.raises(OutputValueValidationError):
            TaskResultProcessor().validate_output_values(
                {"t1": _mutated(field, item, "assign")}, "CheckProbe"
            )

    @pytest.mark.parametrize("item", UNVALIDATED_INVALID, ids=_stable_id)
    def test_validate_fidelity_rejects_a_changed_value(self, item: object) -> None:
        outputs = {"x90_gate_fidelity": _mutated("value", item, "copy")}

        with pytest.raises(FidelityValidationError, match="is not finite"):
            TaskResultProcessor().validate_fidelity(outputs, "CheckProbe")

    @pytest.mark.parametrize("r2", UNVALIDATED_INVALID, ids=_stable_id)
    def test_validate_r2_rejects_a_non_number(self, r2: object) -> None:
        r2_by_qid: dict[str, Any] = {"0": r2}

        with pytest.raises(R2ValidationError, match="not finite"):
            TaskResultProcessor().validate_r2(r2_by_qid, "0", threshold=0.0)

    @pytest.mark.parametrize("r2", UNVALIDATED_INVALID, ids=_stable_id)
    def test_evaluate_r2_fails_a_result_built_without_validation(self, r2: object) -> None:
        result = PostProcessResult.model_construct(output_parameters={}, quality_metrics={"r2": r2})

        evaluation = evaluate_r2(TaskResultProcessor(), _probe_task(), "0", result)

        assert evaluation.passed is False
        with pytest.raises(ValueError, match="R² value is not finite"):
            evaluation.raise_if_failed()

    @pytest.mark.parametrize("flag", [np.bool_(True), np.bool_(False)], ids=_stable_id)
    def test_a_numpy_bool_r2_is_refused_end_to_end(self, flag: Any) -> None:
        # Pydantic would coerce np.True_ to 1.0, a perfect fit that passes any threshold.
        with pytest.raises(ValidationError, match="not bools"):
            PostProcessResult(output_parameters={}, quality_metrics={"r2": flag})
        result = PostProcessResult.model_construct(
            output_parameters={}, quality_metrics={"r2": flag}
        )
        r2_by_qid: dict[str, Any] = {"0": flag}

        with pytest.raises(R2ValidationError, match="not finite"):
            TaskResultProcessor().validate_r2(r2_by_qid, "0", threshold=0.9)
        assert evaluate_r2(TaskResultProcessor(), _probe_task(), "0", result).passed is False
        assert _probe_task().r2_is_lower_than_threshold(flag) is True


class TestStoreOutputParameters:
    @pytest.mark.parametrize("how", ["assign", "copy"])
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", UNVALIDATED_INVALID, ids=_stable_id)
    def test_a_changed_value_stores_nothing(self, how: str, field: str, item: object) -> None:
        state_manager = MagicMock()

        with pytest.raises(ValueError, match=r"not a finite number for CheckProbe\.t1"):
            store_output_parameters(
                state_manager=state_manager,
                result_processor=TaskResultProcessor(),
                execution_id="exec-7",
                task=_probe_task(),
                output_parameters={
                    "frequency": OutputParameterModel(value=5.0, unit="GHz"),
                    "t1": _mutated(field, item, how),
                },
                qid="0",
            )
        state_manager.get_task.assert_not_called()
        state_manager.put_output_parameters.assert_not_called()


class TestResultSaverPublication:
    @staticmethod
    def _save(output_parameters: dict[str, Any]) -> SimpleNamespace:
        state_manager = MagicMock()
        state_manager.get_task.return_value = SimpleNamespace(
            output_parameters=output_parameters, status=TaskStatusModel.RUNNING
        )
        execution_record = cast(
            "ExecutionRecord",
            SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
        )
        backend = MagicMock()
        # The mock serves as each of its own capabilities, so it records the note update.
        backend.get_capability.side_effect = lambda _capability_type: backend
        saver = ResultSaver(
            state_manager=state_manager,
            username="alice",
            calib_dir="/tmp/calib",
            task_manager_id="tm-1",
        )
        with (
            patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo,
            patch("qdash.repository.MongoCouplingCalibrationRepository") as coupling_repo,
        ):
            saver.save(_probe_task(), execution_record, "0", backend)
        return SimpleNamespace(
            backend=backend,
            qubit_repo=qubit_repo.return_value,
            coupling_repo=coupling_repo.return_value,
        )

    @pytest.mark.parametrize("shape", ["model", "dict"])
    @pytest.mark.parametrize("field", FIELDS)
    @pytest.mark.parametrize("item", UNVALIDATED_INVALID, ids=_stable_id)
    def test_an_invalid_output_publishes_nothing(
        self, shape: str, field: str, item: object
    ) -> None:
        bad = _mutated(field, item, "assign")
        outputs = {
            "frequency": OutputParameterModel(value=5.0, unit="GHz"),
            "t1": bad if shape == "model" else {"value": bad.value, "error": bad.error},
        }

        refusal = rf"Refusing to publish CheckProbe\.t1: its {field}"

        with (
            patch.object(ResultSaver, "_write_calibration_db") as write,
            patch.object(ResultSaver, "_update_backend_params") as sync,
            pytest.raises(ValueError, match=refusal),
        ):
            self._save(outputs)
        write.assert_not_called()
        sync.assert_not_called()

    def test_a_valid_output_with_a_measured_zero_is_published(self) -> None:
        outputs = {
            "frequency": OutputParameterModel(value=0.0, error=0.0, unit="GHz"),
            "t1": OutputParameterModel(value=None, unit="μs"),
        }
        written = self._save(outputs)

        written.backend.update_note.assert_called_once()
        [call] = written.qubit_repo.update_calib_data.call_args_list
        published = call.kwargs["output_parameters"]
        assert published["qubit_frequency"]["value"] == 0.0
        assert published["t1"].value is None


class TestHistoricalCalibrationRecords:
    @pytest.mark.parametrize("number", [math.nan, math.inf, -math.inf])
    def test_non_finite_coupling_records_read_as_missing(self, number: float) -> None:
        coupling = CouplingModel(
            qid="0-1",
            data={
                "zx90_gate_fidelity": {"value": number, "error": number, "unit": ""},
                "cr_amplitude": {"value": 0.0, "error": 0, "unit": "a.u."},
            },
        )

        assert coupling.data["zx90_gate_fidelity"] == {"value": None, "error": None, "unit": ""}
        assert coupling.data["cr_amplitude"] == {"value": 0.0, "error": 0, "unit": "a.u."}

    def test_qubit_and_coupling_records_share_one_sanitizer(self) -> None:
        record = {"t1": {"value": math.nan, "unit": "μs"}, "t2": {"value": 0, "unit": "μs"}}

        assert QubitModel(qid="0", data=record).data == CouplingModel(qid="0-1", data=record).data
        assert record["t1"]["value"] is not None
