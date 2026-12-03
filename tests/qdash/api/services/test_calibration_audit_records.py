"""Tests for the record loading and fact helpers of a calibration session's audit.

The collections are replaced by in-memory fakes that return every stored record, so these
tests pin what the loader itself decides: which run a step execution belongs to, the order
executions and tasks are read in, and which queries are issued at all.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.api.services import calibration_audit_records as records_module
from qdash.api.services.calibration_audit_records import (
    AuditTaskProjection,
    CalibrationAuditRecords,
    number,
    param_value,
    requested_task_calls,
    run_target_qids,
    task_facts,
)
from qdash.dbmodel.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationPipelineRunDocument,
    CalibrationSessionDocument,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

BASE = datetime(2026, 11, 20, tzinfo=UTC)


class _FakeCollection:
    """A raw collection that returns every stored record and keeps the filters it got."""

    def __init__(self, docs: Iterable[dict[str, Any]]) -> None:
        self.docs = list(docs)
        self.queries: list[dict[str, Any]] = []

    def find(self, query: dict[str, Any], *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        return list(self.docs)


class _FakeDocument:
    """A document class whose ``find(...).run()`` and raw collection read from memory."""

    def __init__(self, records: Iterable[Any] = (), raw: Iterable[dict[str, Any]] = ()) -> None:
        self.records = list(records)
        self.collection = _FakeCollection(raw)

    def find(self, *_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(run=lambda: list(self.records))

    def get_motor_collection(self) -> _FakeCollection:
        return self.collection


def _session() -> CalibrationSessionDocument:
    session = CalibrationSessionDocument.model_construct(
        project_id="project-1", chip_id="chip-1", calibration_session_id="cs-1"
    )
    return cast("CalibrationSessionDocument", session)


def _run(run_id: str, flow_run_id: str | None = None, **fields: Any) -> Any:
    return CalibrationPipelineRunDocument.model_construct(
        run_id=run_id, flow_run_id=flow_run_id, **fields
    )


def _decision(*task_ids: str) -> CalibrationDecisionDocument:
    decision = CalibrationDecisionDocument.model_construct(
        decision_id="decision-1", evidence_task_ids=list(task_ids)
    )
    return cast("CalibrationDecisionDocument", decision)


def _execution(
    execution_id: str,
    *,
    start_at: datetime | None,
    stamp: str | None = None,
    flow_run_id: str | None = None,
) -> dict[str, Any]:
    note: dict[str, Any] = {"step_index": 0}
    if stamp is not None:
        note["calibration_run_id"] = stamp
    if flow_run_id is not None:
        note["flow_run_id"] = flow_run_id
    return {"execution_id": execution_id, "status": "completed", "start_at": start_at, "note": note}


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runs: Iterable[Any] = (),
    decisions: Iterable[CalibrationDecisionDocument] = (),
    executions: Iterable[dict[str, Any]] = (),
    tasks: Iterable[dict[str, Any]] = (),
) -> tuple[_FakeCollection, _FakeCollection]:
    execution_docs = _FakeDocument(raw=executions)
    task_docs = _FakeDocument(raw=tasks)
    monkeypatch.setattr(records_module, "CalibrationPipelineRunDocument", _FakeDocument(runs))
    monkeypatch.setattr(records_module, "CalibrationDecisionDocument", _FakeDocument(decisions))
    monkeypatch.setattr(records_module, "AgentSessionDocument", _FakeDocument())
    monkeypatch.setattr(records_module, "ExecutionHistoryDocument", execution_docs)
    monkeypatch.setattr(records_module, "TaskResultHistoryDocument", task_docs)
    return execution_docs.collection, task_docs.collection


def test_run_target_qids_reads_documents_and_projections() -> None:
    document = _run("run-1", response={"targets": {"qids": [0, "1"]}})
    assert run_target_qids(document) == ["0", "1"]
    assert run_target_qids({"response": {"targets": {"qids": ["2"]}}}) == ["2"]


@pytest.mark.parametrize(
    "response",
    [None, {}, {"targets": None}, {"targets": ["0"]}, {"targets": {"qids": "0"}}],
)
def test_run_target_qids_is_empty_without_resolved_qids(response: Any) -> None:
    assert run_target_qids({"response": response}) == []
    assert run_target_qids(_run("run-1", response=response)) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [(3, 3.0), (2.5, 2.5), (True, None), (False, None), ("3", None), (None, None)],
)
def test_number_accepts_only_real_numbers(value: Any, expected: float | None) -> None:
    assert number(value) == expected


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"value": 3, "unit": "ns"}, 3),
        ({"value": [1, 2]}, None),
        ({}, None),
        ("bare", "bare"),
        (float("nan"), None),
        ([1], None),
    ],
)
def test_param_value_unwraps_a_stored_entry_to_a_scalar(entry: Any, expected: Any) -> None:
    assert param_value(entry) == expected


def test_requested_task_calls_names_each_call_with_scalar_run_parameters() -> None:
    spec = {
        "steps": [
            {
                "step_name": "coarse",
                "tasks": [
                    "CheckRabi",
                    {
                        "name": "CheckT1",
                        "call_id": "t1-a",
                        "run": {"shots": {"value": 1024}, "amps": [0.1, 0.2], "mode": "fast"},
                    },
                    42,
                ],
            },
            "not a step",
            {"name": "fine", "tasks": [{"name": "CheckT2", "run": "not a mapping"}]},
            {"tasks": [{"call_id": "anonymous"}]},
        ]
    }

    assert requested_task_calls(spec) == [
        {"step": "coarse", "task_name": "CheckRabi", "call_id": None, "run": {}},
        {
            "step": "coarse",
            "task_name": "CheckT1",
            "call_id": "t1-a",
            "run": {"amps": None, "mode": "fast", "shots": 1024},
        },
        {"step": "fine", "task_name": "CheckT2", "call_id": None, "run": {}},
        {"step": "steps[3]", "task_name": "", "call_id": "anonymous", "run": {}},
    ]
    assert list(requested_task_calls(spec)[1]["run"]) == ["amps", "mode", "shots"]


@pytest.mark.parametrize("spec", [None, {}, {"steps": None}, {"steps": []}])
def test_requested_task_calls_is_empty_without_steps(spec: dict[str, Any] | None) -> None:
    assert requested_task_calls(spec) == []


def test_task_facts_keeps_scalars_and_counts_what_it_leaves_out() -> None:
    task: AuditTaskProjection = {
        "task_id": "task-1",
        "name": "CheckT1",
        "qid": "0",
        "status": "completed",
        "execution_id": "exec-1",
        "elapsed_time": 12,
        "output_parameters": {
            "t1": {"value": 42.0, "unit": "us", "error": 1.5},
            "trace": {"value": [1, 2, 3]},
        },
        "run_parameters": {"shots": {"value": 1024}, "amps": [0.1]},
    }

    assert task_facts(task) == {
        "task_id": "task-1",
        "name": "CheckT1",
        "qid": "0",
        "status": "completed",
        "execution_id": "exec-1",
        "elapsed_seconds": 12.0,
        "executed_run_parameters": {"shots": {"value": 1024}},
        "outputs": {"t1": {"value": 42.0, "unit": "us", "error": 1.5}},
        "omitted_non_scalar_or_extra_parameters": 2,
    }


def test_task_facts_of_a_sparse_projection_reports_nothing_omitted() -> None:
    facts = task_facts({"task_id": "task-1"})

    assert facts == {
        "task_id": "task-1",
        "name": None,
        "qid": None,
        "status": None,
        "execution_id": None,
        "elapsed_seconds": None,
        "executed_run_parameters": {},
        "outputs": {},
    }


def test_stamp_names_the_run_and_only_unstamped_executions_fall_back_to_flow_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executions, _ = _install(
        monkeypatch,
        runs=[_run("run-a", "flow-a"), _run("run-b", "flow-b"), _run("run-c", "")],
        executions=[
            _execution("by-flow", start_at=BASE, flow_run_id="flow-a"),
            # A stamp wins over a flow run id that names another run.
            _execution("stamped", start_at=BASE, stamp="run-b", flow_run_id="flow-a"),
            # A stamp of a run outside the session links nothing, even with a known flow run.
            _execution("foreign", start_at=BASE, stamp="run-x", flow_run_id="flow-a"),
            # An empty stamp is no stamp.
            _execution("empty-stamp", start_at=BASE, stamp="", flow_run_id="flow-b"),
            _execution("unknown-flow", start_at=BASE, flow_run_id="flow-z"),
        ],
    )

    records = CalibrationAuditRecords(_session())

    assert [e["execution_id"] for e in records.executions_of(_run("run-a"))] == ["by-flow"]
    assert [e["execution_id"] for e in records.executions_of(_run("run-b"))] == [
        "empty-stamp",
        "stamped",
    ]
    assert records.executions_of(_run("run-c")) == []
    (query,) = executions.queries
    assert query["$or"] == [
        {"note.calibration_run_id": {"$in": ["run-a", "run-b", "run-c"]}},
        # A run without a flow run id is matched by its stamp only.
        {
            "note.flow_run_id": {"$in": ["flow-a", "flow-b"]},
            "note.calibration_run_id": {"$exists": False},
        },
    ]


def test_executions_are_ordered_by_start_with_undated_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    naive_later = (BASE + timedelta(minutes=5)).replace(tzinfo=None)
    _install(
        monkeypatch,
        runs=[_run("run-a", "flow-a")],
        executions=[
            _execution("late", start_at=naive_later, stamp="run-a"),
            _execution("b-early", start_at=BASE, stamp="run-a"),
            _execution("a-early", start_at=BASE, stamp="run-a"),
            _execution("undated", start_at=None, stamp="run-a"),
        ],
    )

    records = CalibrationAuditRecords(_session())
    executions = records.executions_of(_run("run-a"))

    assert [e["execution_id"] for e in executions] == ["undated", "a-early", "b-early", "late"]
    executions.clear()
    assert len(records.executions_of(_run("run-a"))) == 4


def test_tasks_are_read_once_for_run_executions_and_cited_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tasks = _install(
        monkeypatch,
        runs=[_run("run-a", "flow-a")],
        decisions=[_decision("cited", "cited")],
        executions=[
            _execution("exec-2", start_at=BASE + timedelta(minutes=1), stamp="run-a"),
            _execution("exec-1", start_at=BASE, stamp="run-a"),
        ],
        tasks=[
            {"task_id": "t-2a", "execution_id": "exec-2"},
            {"task_id": "t-1a", "execution_id": "exec-1"},
            {"task_id": "t-1b", "execution_id": "exec-1"},
            {"task_id": "cited", "execution_id": "exec-elsewhere"},
        ],
    )

    records = CalibrationAuditRecords(_session())

    (query,) = tasks.queries
    assert query == {
        "project_id": "project-1",
        "chip_id": "chip-1",
        "$or": [
            {"execution_id": {"$in": ["exec-1", "exec-2"]}},
            {"task_id": {"$in": ["cited"]}},
        ],
    }
    assert [t["task_id"] for t in records.run_tasks(_run("run-a"))] == ["t-1a", "t-1b", "t-2a"]
    assert sorted(records.tasks) == ["cited", "t-1a", "t-1b", "t-2a"]
    assert [t["task_id"] for t in records.tasks_by_execution["exec-elsewhere"]] == ["cited"]


def test_a_session_without_runs_or_citations_issues_no_raw_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executions, tasks = _install(monkeypatch, decisions=[_decision()])

    records = CalibrationAuditRecords(_session())

    assert executions.queries == []
    assert tasks.queries == []
    assert records.flows == {}
    assert records.tasks == {}
    assert records.run_tasks(_run("run-a")) == []


def test_cited_results_are_read_without_any_run(monkeypatch: pytest.MonkeyPatch) -> None:
    executions, tasks = _install(
        monkeypatch,
        decisions=[_decision("cited")],
        tasks=[{"task_id": "cited", "execution_id": "exec-1"}],
    )

    records = CalibrationAuditRecords(_session())

    assert executions.queries == []
    assert [q["$or"] for q in tasks.queries] == [[{"task_id": {"$in": ["cited"]}}]]
    assert records.tasks["cited"] == {"task_id": "cited", "execution_id": "exec-1"}
