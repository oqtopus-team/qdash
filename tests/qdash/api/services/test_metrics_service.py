"""Tests for metrics_service helpers."""

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from starlette.exceptions import HTTPException

from qdash.api.services.metrics_service import MetricsService, _parse_date_range
from qdash.common.config.metrics import load_metrics_config
from qdash.common.units import Unit
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository


def test_coupling_strength_is_extracted_with_mhz_display_config():
    repository = MagicMock()
    repository.aggregate_latest_metrics.return_value = {
        "qubit_qubit_coupling_strength": {
            "0-1": {"value": 0.005, "task_id": "task-1", "execution_id": "exec-1"}
        }
    }
    service = MetricsService(repository, MagicMock())

    metrics = service.extract_entity_metrics("chip-1", "project-1", "coupling")

    assert (
        "qubit_qubit_coupling_strength"
        in repository.aggregate_latest_metrics.call_args.kwargs["metric_keys"]
    )
    result = metrics["qubit_qubit_coupling_strength"]["0-1"]
    assert result.value == pytest.approx(0.005)
    assert result.task_id == "task-1"
    metadata = load_metrics_config().coupling_metrics["qubit_qubit_coupling_strength"]
    assert metadata.unit == "MHz"
    assert metadata.scale == 1000
    assert result.value is not None
    assert result.value * metadata.scale == pytest.approx(5.0)
    assert metadata.evaluation.mode == "none"


def test_static_zz_interaction_is_stored_in_ghz_and_displayed_in_khz():
    metadata = load_metrics_config().coupling_metrics["static_zz_interaction"]
    assert metadata.unit == "kHz"
    assert -0.00002 * metadata.scale == pytest.approx(-20.0)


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
        with pytest.raises(HTTPException) as exc_info:
            _parse_date_range("not-a-date", None)
        assert exc_info.value.status_code == 400

    def test_inverted_range_raises_400(self):
        with pytest.raises(HTTPException) as exc_info:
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
    assert target_units["qubit_qubit_coupling_strength"] == Unit.GHz
    assert target_units["static_zz_interaction"] == Unit.GHz
    assert target_units["zx90_gate_time"] == Unit.ns
    assert target_units["bell_state_fidelity"] is None


def _insert_anharmonicity(seq: int, value: float, unit: str) -> None:
    TaskResultHistoryDocument.get_motor_collection().insert_one(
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
            "output_parameters": {"qubit_anharmonicity": {"value": value, "unit": unit}},
            "output_parameter_names": ["qubit_anharmonicity"],
            "note": {},
            "figure_path": [],
            "start_at": datetime(2026, 1, seq, tzinfo=timezone.utc),
            "end_at": None,
            "elapsed_time": None,
            "task_type": "qubit",
            "system_info": SystemInfoModel().model_dump(),
            "qid": "0",
            "tags": [],
        }
    )


@pytest.mark.parametrize(
    ("selection_mode", "expected_value", "expected_task"),
    [("latest", -0.23, "task-3"), ("best", -0.2, "task-2")],
)
def test_mixed_unit_anharmonicity_is_returned_in_ghz(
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
        start_at=datetime(2026, 1, seq, tzinfo=timezone.utc),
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
        _history_doc(1, {"value": -0.2}),
    ]
    service = MetricsService(repository, MagicMock())

    response = service.get_metric_history(
        "chip-1", "0", "project-1", "alice", "qubit_anharmonicity", "qubit"
    )

    assert [item.value for item in response.history] == pytest.approx([-0.23, -0.21, -0.2])
    # The raw output parameters stay as stored.
    first_output = response.history[0].output_parameters
    assert first_output is not None
    assert first_output["qubit_anharmonicity"]["value"] == -230.0


def test_metric_history_omits_records_in_an_incompatible_unit():
    repository = MagicMock()
    repository.find.return_value = [
        _history_doc(4, {"value": -0.2, "unit": "V"}),
        _history_doc(3, {"value": -230.0, "unit": "MHz"}),
        _history_doc(2, {"value": -0.21, "unit": "  "}),
        _history_doc(1, {"value": -0.22}),
    ]
    service = MetricsService(repository, MagicMock())

    response = service.get_metric_history(
        "chip-1", "0", "project-1", "alice", "qubit_anharmonicity", "qubit"
    )

    assert [item.execution_id for item in response.history] == ["exec-3", "exec-2", "exec-1"]
    assert [item.value for item in response.history] == pytest.approx([-0.23, -0.21, -0.22])
