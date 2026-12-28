"""Parity and payload tests of the compact reads against the full reads they project."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.dependencies import get_metrics_service, get_task_result_service
from qdash.api.lib.project import get_project_context
from qdash.api.routers import metrics, task_result
from qdash.api.schemas.metrics import CompactMetricPoint, MetricSeriesResponse
from qdash.api.schemas.task_result import LatestTaskResultSummaryResponse, TaskResultSummary
from qdash.api.services.metrics_service import MetricsService
from qdash.api.services.task_result_service import TaskResultService
from qdash.common.utils.datetime import now
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.task_result_history import (
    MetricSeriesRow,
    MongoTaskResultHistoryRepository,
    TaskResultSummaryRow,
)
from qdash.repository.types import SortDirection

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.repository.protocols import ChipRepository

EntityType = Literal["qubit", "coupling"]

HEAVY_FIELDS = {
    "input_parameters",
    "output_parameters",
    "run_parameters",
    "note",
    "figure_path",
    "json_figure_path",
    "raw_data_path",
    "stack_trace",
    "system_info",
}


class _Chips:
    def __init__(self, qids: Sequence[str], coupling_ids: Sequence[str] = ()) -> None:
        self._qids = list(qids)
        self._coupling_ids = list(coupling_ids)

    def get_qubit_ids(self, _project_id: str, _chip_id: str) -> list[str]:
        return self._qids

    def get_coupling_ids(self, _project_id: str, _chip_id: str) -> list[str]:
        return self._coupling_ids


def _metrics_service() -> MetricsService:
    return MetricsService(MongoTaskResultHistoryRepository(), cast("ChipRepository", _Chips([])))


def _task_result_service(chips: _Chips) -> TaskResultService:
    return TaskResultService(cast("ChipRepository", chips), MongoTaskResultHistoryRepository())


def _insert(task_id: str, **fields: Any) -> None:
    """Store a raw row, so that legacy values the models would reject on insert can be seeded."""
    start_at = fields.pop("start_at", now() - timedelta(hours=1))
    qid = fields.get("qid", "0")
    TaskResultHistoryDocument.get_collection().insert_one(
        {
            "project_id": "proj-1",
            "chip_id": "chip-1",
            "username": "alice",
            "task_id": task_id,
            "execution_id": f"exec-{task_id}",
            "name": "CheckRabi",
            "upstream_id": "",
            "status": "completed",
            "message": "",
            "stack_trace": "",
            "input_parameters": {},
            "output_parameters": {},
            "output_parameter_names": [],
            "run_parameters": {},
            "note": {},
            "figure_path": [],
            "json_figure_path": [],
            "raw_data_path": [],
            "start_at": start_at,
            "end_at": start_at + timedelta(minutes=1) if start_at else None,
            "elapsed_time": 60.0,
            "task_type": "coupling" if "-" in qid else "qubit",
            "system_info": {"created_at": datetime(2026, 1, 1, tzinfo=UTC)},
            "qid": qid,
            "tags": [],
            **fields,
        }
    )


def _insert_metric(task_id: str, metric: str, output: Any, **fields: Any) -> None:
    _insert(
        task_id,
        output_parameters={metric: output, "unrelated": {"value": 1.0, "unit": "a.u."}},
        **fields,
    )


def _assert_series_matches_history(
    qid: str, metric: str, entity_type: EntityType, **window: Any
) -> MetricSeriesResponse:
    """Check that every field the two responses share is equal, and return the series."""
    service = _metrics_service()
    args = ("chip-1", qid, "proj-1", "alice", metric, entity_type)
    history = service.get_metric_history(*args, **window)
    series = service.get_metric_series(*args, **window)

    shared = set(CompactMetricPoint.model_fields) - {"error", "unit"}
    assert [point.model_dump(include=shared) for point in series.points] == [
        item.model_dump(include=shared) for item in history.history
    ]
    assert series.model_dump(exclude={"points"}) == history.model_dump(exclude={"history"})
    return series


def test_series_converts_units_and_skips_unreadable_values_like_the_history(init_db: Any) -> None:
    metric = "qubit_anharmonicity"
    outputs: dict[str, Any] = {
        "mhz": {"value": -230.0, "error": 2.0, "unit": "MHz"},
        "ghz": {"value": -0.21, "error": 0.001, "unit": "GHz"},
        "no-error": {"value": -0.22, "unit": "GHz"},
        "nan-error": {"value": -240.0, "error": float("nan"), "unit": "MHz"},
        "zero": {"value": 0, "unit": "MHz"},
        "nan": {"value": float("nan"), "unit": "MHz"},
        "inf": {"value": float("inf"), "unit": "MHz"},
        "bool": {"value": True, "unit": "MHz"},
        "text": {"value": "-230", "unit": "MHz"},
        "none": {"value": None, "unit": "MHz"},
        "volts": {"value": -0.2, "unit": "V"},
        "unlabeled": {"value": -230.0},
        "blank-unit": {"value": -230.0, "unit": " "},
        "bare": -230.0,
        "null": None,
    }
    for minutes, (task_id, output) in enumerate(outputs.items()):
        _insert_metric(task_id, metric, output, start_at=now() - timedelta(minutes=minutes))

    series = _assert_series_matches_history("0", metric, "qubit")

    assert [(p.task_id, p.value, p.error, p.unit) for p in series.points] == [
        ("mhz", -230.0, 2.0, "MHz"),
        ("ghz", pytest.approx(-210.0), pytest.approx(1.0), "MHz"),
        ("no-error", pytest.approx(-220.0), None, "MHz"),
        ("nan-error", -240.0, None, "MHz"),
        ("zero", 0.0, None, "MHz"),
    ]


def test_series_reads_a_boolean_error_as_missing_and_keeps_a_zero_error(init_db: Any) -> None:
    errors: dict[str, Any] = {"true": True, "false": False, "float-zero": 0.0, "int-zero": 0}
    for minutes, (task_id, error) in enumerate(errors.items()):
        _insert_metric(
            task_id,
            "t1",
            {"value": 30.0, "error": error, "unit": "μs"},
            start_at=now() - timedelta(minutes=minutes),
        )

    series = _assert_series_matches_history("0", "t1", "qubit")

    assert [(p.task_id, p.value, p.error) for p in series.points] == [
        ("true", 30.0, None),
        ("false", 30.0, None),
        ("float-zero", 30.0, 0.0),
        ("int-zero", 30.0, 0.0),
    ]


def test_series_keeps_the_recorded_unit_of_a_metric_without_a_storage_unit(init_db: Any) -> None:
    metric = "zx90_gate_fidelity"
    outputs: dict[str, Any] = {
        "fraction": {"value": 0.98, "error": 0.01, "unit": "a.u."},
        "unlabeled": {"value": 0.97},
        "wrong": {"value": 0.96, "unit": "MHz"},
        "bare": 0.95,
    }
    for minutes, (task_id, output) in enumerate(outputs.items()):
        _insert_metric(
            task_id, metric, output, qid="0-1", start_at=now() - timedelta(minutes=minutes)
        )
    _insert_metric("reversed", metric, {"value": 0.9}, qid="1-0")

    series = _assert_series_matches_history("0-1", metric, "coupling")

    assert [(p.task_id, p.value, p.error, p.unit) for p in series.points] == [
        ("fraction", 0.98, 0.01, "a.u."),
        ("unlabeled", 0.97, None, None),
        ("bare", 0.95, None, None),
    ]


def test_series_of_a_parameter_outside_the_metrics_config_matches_the_history(
    init_db: Any,
) -> None:
    _insert_metric("custom", "custom_level", {"value": -12.5, "unit": "dBm"})

    series = _assert_series_matches_history("0", "custom_level", "qubit")

    assert [(p.value, p.unit) for p in series.points] == [(-12.5, "dBm")]


@pytest.mark.parametrize("qid", ["1", "Q01", "Q001", "01"])
def test_series_resolves_qubit_ids_like_the_history(init_db: Any, qid: str) -> None:
    for minutes, stored in enumerate(["1", "Q01", "Q001", "10", "Q10"]):
        _insert_metric(
            f"task-{stored}",
            "t1",
            {"value": 30.0, "unit": "μs"},
            qid=stored,
            start_at=now() - timedelta(minutes=minutes),
        )

    series = _assert_series_matches_history(qid, "t1", "qubit")

    assert [p.task_id for p in series.points] == ["task-1", "task-Q01", "task-Q001"]
    assert series.qid == qid


@pytest.mark.parametrize(
    ("window", "expected"),
    [
        ({}, ["day-0", "day-10", "day-20"]),
        ({"within_days": 15}, ["day-0", "day-10"]),
        ({"within_days": None}, ["day-0", "day-10", "day-20", "day-40"]),
        ({"within_days": None, "limit": 3}, ["day-0", "day-10"]),
        ({"limit": 1}, ["day-0"]),
    ],
)
def test_series_applies_the_window_and_limit_like_the_history(
    init_db: Any, window: dict[str, Any], expected: list[str]
) -> None:
    for days in (40, 0, 20, 10):
        _insert_metric(
            f"day-{days}",
            "t1",
            {"value": 30.0 + days, "unit": "μs"},
            start_at=now() - timedelta(days=days, minutes=1),
        )
    # An unreadable value takes a place within the limit in both reads.
    _insert_metric(
        "nan", "t1", {"value": float("nan"), "unit": "μs"}, start_at=now() - timedelta(days=5)
    )

    series = _assert_series_matches_history("0", "t1", "qubit", **window)

    assert [p.task_id for p in series.points] == expected


def test_series_keeps_the_source_exclusion_and_calibration_time(init_db: Any) -> None:
    calibrated_at = datetime(2026, 1, 2, 3, tzinfo=UTC)
    excluded_at = datetime(2026, 1, 3, tzinfo=UTC)
    _insert_metric(
        "excluded",
        "t1",
        {
            "value": 30.0,
            "unit": "μs",
            "task_id": "measured-by",
            "calibrated_at": calibrated_at.isoformat(),
        },
        excluded=True,
        excluded_reason="TLS",
        excluded_by="bob",
        excluded_by_user_id="user-2",
        excluded_at=excluded_at,
    )
    _insert_metric("undated", "t1", {"value": 31.0, "unit": "μs"}, start_at=None)

    series = _assert_series_matches_history("0", "t1", "qubit", within_days=None)

    excluded, undated = series.points
    assert (excluded.task_id, excluded.execution_id) == ("measured-by", "exec-excluded")
    assert excluded.calibrated_at == calibrated_at
    assert (excluded.excluded, excluded.excluded_reason) == (True, "TLS")
    assert (excluded.excluded_by, excluded.excluded_by_user_id) == ("bob", "user-2")
    # Without a start or end time, both reads date the point by when the record was created.
    assert undated.timestamp.replace(tzinfo=UTC) == datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("metric", ["", "$t1", "t1.value", "missing"])
def test_series_of_a_name_that_is_no_stored_metric_is_empty(init_db: Any, metric: str) -> None:
    _insert_metric("task-1", "t1", {"value": 30.0, "unit": "μs"})

    series = _metrics_service().get_metric_series("chip-1", "0", "proj-1", "alice", metric, "qubit")

    assert series.points == []


def test_series_reads_only_the_requested_metric_from_mongo(init_db: Any) -> None:
    _insert_metric(
        "task-1", "t1", {"value": 30.0, "unit": "μs"}, input_parameters="x", note="x", tags="x"
    )

    rows = MongoTaskResultHistoryRepository().find_metric_series(
        {"project_id": "proj-1"}, metric="t1", sort=[("start_at", SortDirection.DESCENDING)]
    )

    assert [set(row.output_parameters) for row in rows] == [{"t1"}]
    heavy = HEAVY_FIELDS - {"output_parameters", "system_info"}
    assert heavy.isdisjoint(MetricSeriesRow.model_fields)
    assert HEAVY_FIELDS.isdisjoint(CompactMetricPoint.model_fields)


def _assert_summaries_match_results(
    chips: _Chips, entity_type: EntityType
) -> LatestTaskResultSummaryResponse:
    """Check that every field the two responses share is equal, and return the summaries."""
    service = _task_result_service(chips)
    full = service.get_latest_results("proj-1", "chip-1", "CheckRabi", entity_type)
    summary = service.get_latest_result_summaries("proj-1", "chip-1", "CheckRabi", entity_type)

    assert summary.task_name == full.task_name
    assert list(summary.result) == list(full.result)
    shared = set(TaskResultSummary.model_fields) - {"figure_count"}
    for qid, result in full.result.items():
        assert summary.result[qid].model_dump(include=shared) == result.model_dump(include=shared)
        figures = [path for path in result.figure_path or [] if path.strip()]
        assert summary.result[qid].figure_count == len(figures)
    return summary


def test_summaries_match_the_full_latest_results(init_db: Any) -> None:
    start = datetime(2026, 5, 5, tzinfo=UTC)
    _insert("q0-old", qid="0", start_at=start, figure_path=["a", "b", "c"])
    _insert(
        "q0-new",
        qid="0",
        start_at=start + timedelta(days=1),
        status="failed",
        message="Fit failed",
        stack_trace="Traceback",
        output_parameter_names=["rabi_frequency"],
        figure_path=["proj-1/a.png", " ", "", "proj-1/b.png"],
        elapsed_time=3725.0,
        warnings=[{"code": "saturated", "message": "Amplitude hit the upper bound"}],
        invocation={"step_id": "step-1", "call_id": "call-1"},
    )
    # Legacy rows hold null where the models expect a value.
    _insert(
        "q1", qid="1", start_at=start, message=None, warnings=None, upstream_id=None, end_at=None
    )
    _insert("q2-other", qid="2", name="CheckT1", start_at=start)
    _insert("q3-other", qid="3", project_id="proj-2", start_at=start)

    summary = _assert_summaries_match_results(_Chips(["0", "1", "2", "3"]), "qubit")

    newest = summary.result["0"]
    assert (newest.task_id, newest.status, newest.figure_count) == ("q0-new", "failed", 2)
    assert newest.elapsed_time == timedelta(seconds=3725)
    assert [warning.code for warning in newest.warnings] == ["saturated"]
    assert (summary.result["1"].message, summary.result["1"].warnings) == ("", [])
    assert summary.result["2"] == TaskResultSummary(name="CheckRabi")
    assert summary.result["3"].status == "pending"


def test_coupling_summaries_match_the_full_latest_results(init_db: Any) -> None:
    _insert("c01", qid="0-1", figure_path=["a.png"])

    summary = _assert_summaries_match_results(_Chips([], ["0-1", "1-2"]), "coupling")

    assert (summary.result["0-1"].figure_count, summary.result["0-1"].default_view) == (1, True)
    assert summary.result["1-2"] == TaskResultSummary(name="CheckRabi", default_view=False)


def test_summaries_of_a_chip_without_entities_fail_like_the_full_results(init_db: Any) -> None:
    service = _task_result_service(_Chips([]))

    with pytest.raises(ValueError, match="has no qubits"):
        service.get_latest_result_summaries("proj-1", "chip-1", "CheckRabi", "qubit")


def test_summaries_leave_heavy_fields_in_mongo(init_db: Any) -> None:
    """A row whose unread fields the full model rejects still lists."""
    _insert("task-1", input_parameters="x", output_parameters="x", note="x", system_info="x")

    summary = _task_result_service(_Chips(["0"])).get_latest_result_summaries(
        "proj-1", "chip-1", "CheckRabi", "qubit"
    )

    assert summary.result["0"].task_id == "task-1"
    assert HEAVY_FIELDS.isdisjoint(TaskResultSummaryRow.Settings.projection)
    assert HEAVY_FIELDS.isdisjoint(TaskResultSummary.model_fields)


def test_summaries_identify_the_call_without_its_settings(init_db: Any) -> None:
    identity = {"step_id": "step-1", "call_id": "call-1", "plan_digest": "digest-1"}
    sweep = {"input": {"amplitude_range": [index / 7 for index in range(2048)]}}
    _insert("swept", qid="0", invocation={**identity, "settings": sweep})
    _insert("null", qid="1", invocation=None)
    _insert("absent", qid="2")
    _insert("call-only", qid="3", invocation={"call_id": "call-2"})
    qids = ["0", "1", "2", "3"]

    rows = MongoTaskResultHistoryRepository().find_latest_summary_by_chip_and_qids(
        project_id="proj-1", chip_id="chip-1", qids=qids, task_names=["CheckRabi"]
    )
    response = _client(qids).get(
        "/task-results/qubits/latest/summary", params={"chip_id": "chip-1", "task": "CheckRabi"}
    )

    assert all(row.invocation is None or row.invocation.settings is None for row in rows)
    result = response.json()["result"]
    assert {qid: result[qid].get("invocation") for qid in qids} == {
        "0": identity,
        "1": None,
        "2": None,
        "3": {"call_id": "call-2"},
    }
    assert "amplitude_range" not in response.text
    assert len(response.content) < 2000


def _parameter(name: str, value: float, unit: str) -> dict[str, Any]:
    return {
        "parameter_name": name,
        "value": value,
        "value_type": "float",
        "error": 0.01,
        "unit": unit,
        "description": f"Synthetic {name} used by the payload fixture",
        "calibrated_at": datetime(2026, 5, 5, tzinfo=UTC),
        "execution_id": "20260505-001",
        "task_id": "",
    }


def _insert_measurement(task_id: str, qid: str, **fields: Any) -> None:
    """Store a result shaped like a Rabi measurement: a dozen parameters and three artifacts."""
    inputs = ["qubit_frequency", "readout_frequency", "readout_amplitude", "control_amplitude"]
    outputs = ["t1", "rabi_frequency", "rabi_amplitude", "rabi_phase", "rabi_offset"]
    artifact = f"proj-1/20260505/001/{{}}/{qid}_CheckRabi"
    _insert(
        task_id,
        qid=qid,
        input_parameters={name: _parameter(name, 5.1, "GHz") for name in inputs},
        output_parameters={
            name: _parameter(name, 31.4, "μs" if name == "t1" else "a.u.") for name in outputs
        },
        output_parameter_names=outputs,
        run_parameters={
            name: {"value": 1024, "value_type": "int", "unit": "a.u.", "description": name}
            for name in ("shots", "interval", "time_range")
        },
        note={"fit": {"r2": 0.99, "popt": [0.1] * 5}},
        figure_path=[f"{artifact.format('fig')}.png"],
        json_figure_path=[f"{artifact.format('fig')}.json"],
        raw_data_path=[f"{artifact.format('raw_data')}.csv"],
        **fields,
    )


def _client(qids: Sequence[str]) -> TestClient:
    app = FastAPI()
    app.include_router(metrics.router, prefix="/metrics")
    app.include_router(task_result.router)
    app.dependency_overrides[get_metrics_service] = _metrics_service
    app.dependency_overrides[get_task_result_service] = lambda: _task_result_service(
        _Chips(qids, ["0-1"])
    )
    app.dependency_overrides[get_project_context] = lambda: SimpleNamespace(
        project_id="proj-1", user=SimpleNamespace(username="alice")
    )
    return TestClient(app)


def _payload_bytes(client: TestClient, path: str, params: dict[str, str]) -> int:
    response = client.get(path, params=params)
    assert response.status_code == 200
    return len(response.content)


def measure_latest_payload(qubit_count: int) -> tuple[int, int]:
    """Response bytes of the full and the summary latest results of a fully measured chip."""
    qids = [str(qid) for qid in range(qubit_count)]
    for qid in qids:
        _insert_measurement(f"task-{qid}", qid)
    client = _client(qids)
    params = {"chip_id": "chip-1", "task": "CheckRabi"}
    return (
        _payload_bytes(client, "/task-results/qubits/latest", params),
        _payload_bytes(client, "/task-results/qubits/latest/summary", params),
    )


def measure_series_payload(point_count: int) -> tuple[int, int]:
    """Response bytes of the full history and the compact series of one qubit's metric."""
    for index in range(point_count):
        _insert_measurement(f"task-{index}", "0", start_at=now() - timedelta(minutes=index + 1))
    client = _client(["0"])
    params = {"metric": "t1"}
    return (
        _payload_bytes(client, "/metrics/chips/chip-1/qubits/0/history", params),
        _payload_bytes(client, "/metrics/chips/chip-1/qubits/0/series", params),
    )


@pytest.mark.parametrize("qubit_count", [64, 144])
def test_summary_payload_is_a_fraction_of_the_full_latest_results(
    init_db: Any, qubit_count: int
) -> None:
    full, summary = measure_latest_payload(qubit_count)

    assert summary < full * 0.2


@pytest.mark.parametrize("point_count", [64, 144])
def test_series_payload_is_a_fraction_of_the_full_history(init_db: Any, point_count: int) -> None:
    full, series = measure_series_payload(point_count)

    assert series < full * 0.2


def test_coupling_endpoints_serve_the_compact_reads(init_db: Any) -> None:
    _insert_metric("task-1", "zx90_gate_fidelity", {"value": 0.98}, qid="0-1")
    client = _client(["0"])

    series = client.get(
        "/metrics/chips/chip-1/couplings/0-1/series", params={"metric": "zx90_gate_fidelity"}
    )
    summary = client.get(
        "/task-results/couplings/latest/summary", params={"chip_id": "chip-1", "task": "CheckRabi"}
    )

    assert (series.status_code, summary.status_code) == (200, 200)
    assert [point["value"] for point in series.json()["points"]] == [0.98]
    assert series.json()["qid"] == "0-1"
    assert summary.json()["result"]["0-1"]["task_id"] == "task-1"
