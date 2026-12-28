"""Tests for metrics_service helpers."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.api.lib.errors import AppError
from qdash.api.services.metrics_service import MetricsService, _parse_date_range
from qdash.common.config.metrics import load_metrics_config
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import Unit
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository


@pytest.mark.parametrize(
    ("key", "value", "unit", "evaluation_mode"),
    [
        ("qubit_qubit_coupling_strength", 5.0, "MHz", "none"),
        ("classical_xt_leakage_db", -40.0, "dB", "minimize"),
    ],
)
def test_coupling_metrics_use_display_config(
    key: str, value: float, unit: str, evaluation_mode: str
) -> None:
    repository = MagicMock()
    repository.aggregate_latest_metrics.return_value = {
        key: {"0-1": {"value": value, "task_id": "task-1", "execution_id": "exec-1"}}
    }
    service = MetricsService(repository, MagicMock())

    metrics = service.extract_entity_metrics("chip-1", "project-1", "coupling")

    assert key in repository.aggregate_latest_metrics.call_args.kwargs["metric_keys"]
    result = metrics[key]["0-1"]
    assert result.value == pytest.approx(value)
    assert result.task_id == "task-1"
    metadata = load_metrics_config().coupling_metrics[key]
    assert metadata.unit == unit
    assert metadata.scale == 1
    assert metadata.evaluation.mode == evaluation_mode


@pytest.mark.parametrize(
    ("section", "metric", "unit"),
    [
        ("qubit_metrics", "qubit_anharmonicity", "MHz"),
        ("coupling_metrics", "qubit_qubit_coupling_strength", "MHz"),
        ("coupling_metrics", "static_zz_interaction", "kHz"),
    ],
)
def test_sub_ghz_frequencies_are_displayed_in_their_storage_unit(section, metric, unit):
    metadata = getattr(load_metrics_config(), section)[metric]
    assert metadata.unit == unit
    assert metadata.scale == 1


def test_readout_amplitude_is_an_overview_qubit_metric_in_arbitrary_units():
    metadata = load_metrics_config().qubit_metrics["readout_amplitude"]

    assert metadata.title == "Readout Amplitude"
    # Matches the a.u. unit of the readout_amplitude task outputs; no display scaling.
    assert metadata.unit == "a.u."
    assert metadata.scale == 1
    # Amplitude has no better direction, so "best" selection must not rank it.
    assert metadata.evaluation.mode == "none"


def test_readout_amplitude_is_extracted_keeping_zero_and_omitting_missing_qubits():
    repository = MagicMock()
    repository.aggregate_latest_metrics.return_value = {
        "readout_amplitude": {
            "0": {"value": 0.12, "task_id": "task-0", "execution_id": "exec-1"},
            "1": {"value": 0.0, "task_id": "task-1", "execution_id": "exec-1"},
        }
    }
    service = MetricsService(repository, MagicMock())

    metrics = service.extract_entity_metrics("chip-1", "project-1", "qubit")

    assert (
        "readout_amplitude" in repository.aggregate_latest_metrics.call_args.kwargs["metric_keys"]
    )
    values = metrics["readout_amplitude"]
    assert values["0"].value == pytest.approx(0.12)
    assert values["0"].task_id == "task-0"
    assert values["1"].value == 0.0
    assert "2" not in values


def test_readout_amplitude_is_skipped_by_best_selection():
    repository = MagicMock()
    repository.aggregate_best_metrics.return_value = {}
    service = MetricsService(repository, MagicMock())

    metrics = service.extract_entity_metrics("chip-1", "project-1", "qubit", selection_mode="best")

    metric_modes = repository.aggregate_best_metrics.call_args.kwargs["metric_modes"]
    assert "readout_amplitude" not in metric_modes
    assert metrics["readout_amplitude"] == {}


def test_latest_fh_metrics_preserve_values_and_reported_stddev():
    repository = MagicMock()
    values = {
        "fh_frequency": 4.516,
        "charging_energy": 0.24,
        "josephson_energy_first_harmonic": 15.0,
        "josephson_energy_second_harmonic": -0.15,
    }
    repository.aggregate_latest_metrics.return_value = {
        name: {"0": {"value": value, "task_id": "task-1", "execution_id": "exec-1", "stddev": 0.0}}
        for name, value in values.items()
    }
    service = MetricsService(repository, MagicMock())

    latest = service.extract_entity_metrics("chip-1", "project-1", "qubit")

    assert values.keys() <= repository.aggregate_latest_metrics.call_args.kwargs["metric_keys"]
    for name, value in values.items():
        assert latest[name]["0"].value == value
        assert latest[name]["0"].stddev == 0.0


class TestParseDateRange:
    """Tests for _parse_date_range absolute date-range parsing."""

    def test_both_none_returns_none_pair(self):
        start, end = _parse_date_range(None, None)
        assert start is None
        assert end is None

    def test_empty_strings_become_none(self):
        start, end = _parse_date_range("", "")
        assert start is None
        assert end is None

    def test_whitespace_only_strings_become_none(self):
        start, end = _parse_date_range("   ", "\t\n")
        assert start is None
        assert end is None

    def test_empty_start_with_valid_end(self):
        start, end = _parse_date_range("", "2026-01-02T00:00:00+09:00")
        assert start is None
        assert isinstance(end, datetime)

    def test_valid_start_with_empty_end(self):
        start, end = _parse_date_range("2026-01-01T00:00:00+09:00", "")
        assert isinstance(start, datetime)
        assert end is None

    def test_valid_iso8601_pair(self):
        start, end = _parse_date_range(
            "2026-01-01T00:00:00+09:00",
            "2026-01-02T00:00:00+09:00",
        )
        assert isinstance(start, datetime)
        assert isinstance(end, datetime)
        assert start < end

    def test_invalid_string_raises_400(self):
        with pytest.raises(AppError) as exc_info:
            _parse_date_range("not-a-date", None)
        assert exc_info.value.status_code == 400

    def test_inverted_range_raises_400(self):
        with pytest.raises(AppError) as exc_info:
            _parse_date_range(
                "2026-01-02T00:00:00+09:00",
                "2026-01-01T00:00:00+09:00",
            )
        assert exc_info.value.status_code == 400
        assert "start_at must be on or before end_at" in exc_info.value.detail


@pytest.mark.parametrize(
    ("selection_mode", "method"),
    [
        ("latest", "aggregate_latest_metrics"),
        ("best", "aggregate_best_metrics"),
        ("average", "aggregate_average_metrics"),
    ],
)
def test_extract_entity_metrics_passes_raw_target_units(selection_mode, method):
    repository = MagicMock()
    getattr(repository, method).return_value = {}
    service = MetricsService(repository, MagicMock())

    service.extract_entity_metrics("chip-1", "project-1", "coupling", selection_mode=selection_mode)

    target_units = getattr(repository, method).call_args.kwargs["target_units"]
    assert target_units["qubit_qubit_coupling_strength"] == Unit.MHz
    assert target_units["static_zz_interaction"] == Unit.kHz
    assert target_units["zx90_gate_time"] == Unit.ns
    assert target_units["bell_state_fidelity"] is None


def _insert_anharmonicity(seq: int, value: float, unit: str) -> None:
    _insert_metric(seq, "qubit_anharmonicity", value, unit)


def _insert_metric(seq: int, metric: str, value: float, unit: str, qid: str = "0") -> None:
    TaskResultHistoryDocument.get_collection().insert_one(
        {
            "project_id": "project-1",
            "chip_id": "chip-1",
            "username": "test",
            "task_id": f"task-{seq}",
            "execution_id": f"exec-{seq}",
            "name": "CheckQubitSpectroscopy",
            "upstream_id": "",
            "status": "completed",
            "message": "",
            "input_parameters": {},
            "output_parameters": {metric: {"value": value, "unit": unit}},
            "output_parameter_names": [metric],
            "note": {},
            "figure_path": [],
            "start_at": datetime(2026, 1, seq, tzinfo=UTC),
            "end_at": None,
            "elapsed_time": None,
            "task_type": "coupling" if "-" in qid else "qubit",
            "system_info": SystemInfoModel().model_dump(),
            "qid": qid,
            "tags": [],
        }
    )


@pytest.mark.parametrize(
    ("selection_mode", "expected_value", "expected_task"),
    [("latest", -230.0, "task-3"), ("best", -200.0, "task-2")],
)
def test_mixed_unit_anharmonicity_is_returned_in_mhz(
    init_db, selection_mode, expected_value, expected_task, monkeypatch
):
    # Make "best" well defined for a metric whose configured mode is "none".
    config = load_metrics_config()
    metadata = config.qubit_metrics["qubit_anharmonicity"]
    patched = metadata.model_copy(
        update={"evaluation": metadata.evaluation.model_copy(update={"mode": "maximize"})}
    )
    monkeypatch.setitem(config.qubit_metrics, "qubit_anharmonicity", patched)
    _insert_anharmonicity(1, -0.21, "GHz")
    _insert_anharmonicity(2, -200.0, "MHz")
    _insert_anharmonicity(3, -230.0, "MHz")
    service = MetricsService(MongoTaskResultHistoryRepository(), MagicMock())

    metrics = service.extract_entity_metrics(
        "chip-1", "project-1", "qubit", selection_mode=selection_mode
    )

    result = metrics["qubit_anharmonicity"]["0"]
    assert result.value == pytest.approx(expected_value)
    assert result.task_id == expected_task


def _history_doc(seq: int, metric_data: dict[str, Any]) -> SimpleNamespace:
    output_parameters = {"qubit_anharmonicity": metric_data}
    return SimpleNamespace(
        output_parameters=output_parameters,
        execution_id=f"exec-{seq}",
        task_id=f"task-{seq}",
        start_at=datetime(2026, 1, seq, tzinfo=UTC),
        end_at=None,
        name="CheckQubitSpectroscopy",
        input_parameters={},
        excluded=False,
        excluded_reason="",
        excluded_by_user_id=None,
        excluded_by=None,
        excluded_at=None,
    )


def test_metric_history_normalizes_each_record_to_the_raw_unit():
    repository = MagicMock()
    repository.find.return_value = [
        _history_doc(3, {"value": -230.0, "unit": "MHz"}),
        _history_doc(2, {"value": -0.21, "unit": "GHz"}),
        _history_doc(1, {"value": -200.0, "unit": "MHz"}),
    ]
    service = MetricsService(repository, MagicMock())

    response = service.get_metric_history(
        "chip-1", "0", "project-1", "alice", "qubit_anharmonicity", "qubit"
    )

    assert [item.value for item in response.history] == pytest.approx([-230.0, -210.0, -200.0])
    # The raw output parameters stay as stored.
    first_output = response.history[0].output_parameters
    assert first_output is not None
    assert first_output["qubit_anharmonicity"]["value"] == -230.0


# Records written before the storage-unit switch hold these metrics in GHz.
LEGACY_GHZ_CASES = [
    pytest.param("qubit", "qubit_anharmonicity", "0", -0.33, -330.0, -310.0, "MHz", id="alpha"),
    pytest.param(
        "coupling", "qubit_qubit_coupling_strength", "0-1", 0.005, 5.0, 4.0, "MHz", id="g"
    ),
    pytest.param("coupling", "static_zz_interaction", "0-1", 0.0001, 100.0, 80.0, "kHz", id="zz"),
]


@pytest.fixture
def mongomock_without_stddev(monkeypatch):
    """Run the real pipelines on mongomock, which does not implement ``$stdDevSamp``."""
    original = TaskResultHistoryDocument.aggregate

    def aggregate(pipeline: list[dict[str, Any]], *args: Any, **kwargs: Any) -> Any:
        stages = [
            {
                "$group": {
                    key: value
                    for key, value in stage["$group"].items()
                    if not (isinstance(value, dict) and "$stdDevSamp" in value)
                }
            }
            if "$group" in stage
            else stage
            for stage in pipeline
        ]
        return original(stages, *args, **kwargs)

    monkeypatch.setattr(TaskResultHistoryDocument, "aggregate", aggregate)


def _with_mode(monkeypatch, entity: str, metric: str, mode: str) -> None:
    config = load_metrics_config()
    section = config.qubit_metrics if entity == "qubit" else config.coupling_metrics
    metadata = section[metric]
    patched = metadata.model_copy(
        update={"evaluation": metadata.evaluation.model_copy(update={"mode": mode})}
    )
    monkeypatch.setitem(section, metric, patched)


@pytest.mark.parametrize("selection_mode", ["latest", "best", "average"])
@pytest.mark.parametrize(
    ("entity", "metric", "qid", "legacy", "converted", "_new", "_unit"), LEGACY_GHZ_CASES
)
def test_legacy_ghz_record_alone_is_returned_in_the_new_storage_unit(
    init_db,
    mongomock_without_stddev,
    monkeypatch,
    selection_mode,
    entity,
    metric,
    qid,
    legacy,
    converted,
    _new,
    _unit,
):
    # "best" skips metrics whose mode is "none", such as coupling strength.
    _with_mode(monkeypatch, entity, metric, "maximize")
    _insert_metric(1, metric, legacy, "GHz", qid)
    service = MetricsService(MongoTaskResultHistoryRepository(), MagicMock())

    metrics = service.extract_entity_metrics(
        "chip-1", "project-1", entity, selection_mode=selection_mode
    )

    assert metrics[metric][qid].value == pytest.approx(converted)


@pytest.mark.parametrize(
    ("selection_mode", "mode", "expected"),
    [
        ("latest", "none", "new"),
        ("best", "maximize", "max"),
        ("best", "minimize", "min"),
        ("average", "none", "mean"),
    ],
)
@pytest.mark.parametrize(
    ("entity", "metric", "qid", "legacy", "converted", "new", "unit"), LEGACY_GHZ_CASES
)
def test_legacy_ghz_and_new_records_are_compared_in_the_new_storage_unit(
    init_db,
    mongomock_without_stddev,
    monkeypatch,
    selection_mode,
    mode,
    expected,
    entity,
    metric,
    qid,
    legacy,
    converted,
    new,
    unit,
):
    _with_mode(monkeypatch, entity, metric, mode)
    _insert_metric(1, metric, legacy, "GHz", qid)
    _insert_metric(2, metric, new, unit, qid)
    service = MetricsService(MongoTaskResultHistoryRepository(), MagicMock())

    metrics = service.extract_entity_metrics(
        "chip-1", "project-1", entity, selection_mode=selection_mode
    )

    values = {
        "new": new,
        "max": max(converted, new),
        "min": min(converted, new),
        "mean": (converted + new) / 2,
    }
    assert metrics[metric][qid].value == pytest.approx(values[expected])


@pytest.mark.parametrize(
    ("entity", "metric", "qid", "legacy", "converted", "new", "unit"), LEGACY_GHZ_CASES
)
def test_metric_history_reads_legacy_ghz_records_in_the_new_storage_unit(
    init_db, entity, metric, qid, legacy, converted, new, unit
):
    _insert_metric(1, metric, legacy, "GHz", qid)
    _insert_metric(2, metric, new, unit, qid)
    service = MetricsService(MongoTaskResultHistoryRepository(), MagicMock())

    response = service.get_metric_history(
        "chip-1", qid, "project-1", "test", metric, entity, within_days=None
    )

    assert [item.value for item in response.history] == pytest.approx([new, converted])


def test_metric_history_omits_records_in_an_incompatible_or_missing_unit():
    repository = MagicMock()
    repository.find.return_value = [
        _history_doc(4, {"value": -0.2, "unit": "V"}),
        _history_doc(3, {"value": -0.23, "unit": "GHz"}),
        _history_doc(2, {"value": -210.0, "unit": "  "}),
        _history_doc(1, {"value": -220.0}),
    ]
    service = MetricsService(repository, MagicMock())

    response = service.get_metric_history(
        "chip-1", "0", "project-1", "alice", "qubit_anharmonicity", "qubit"
    )

    # A record without a unit has an unknown scale (a GHz seed value read as MHz would be
    # 1000x off), so only the record in a convertible unit is kept.
    assert [item.execution_id for item in response.history] == ["exec-3"]
    assert [item.value for item in response.history] == pytest.approx([-230.0])
