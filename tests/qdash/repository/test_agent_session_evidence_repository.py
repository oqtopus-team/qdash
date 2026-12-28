"""Tests for the reads of the executions, results, and evaluations agent actions name."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution.evaluation import EvaluationDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.agent_session_evidence import MongoAgentSessionEvidenceRepository

PROJECT = "proj-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _execution(execution_id: str, *, flow_run_id: str | None = None, **fields: Any) -> None:
    values: dict[str, Any] = {
        "project_id": PROJECT,
        "username": "tester",
        "name": "flow",
        "execution_id": execution_id,
        "calib_data_path": "/tmp/calib",
        "note": {"flow_run_id": flow_run_id} if flow_run_id is not None else {},
        "status": "completed",
        "tags": [],
        "chip_id": "chip-1",
        "message": "",
        "system_info": SystemInfoModel(),
    }
    values.update(fields)
    ExecutionHistoryDocument(**values).save()


def _result(task_id: str, *, end_at: datetime, **fields: Any) -> None:
    values: dict[str, Any] = {
        "project_id": PROJECT,
        "username": "tester",
        "task_id": task_id,
        "name": "CheckRabi",
        "upstream_id": "",
        "status": "completed",
        "message": "",
        "input_parameters": {},
        "output_parameters": {},
        "output_parameter_names": [],
        "note": {},
        "figure_path": [],
        "start_at": None,
        "end_at": end_at,
        "elapsed_time": None,
        "task_type": "qubit",
        "system_info": SystemInfoModel(),
        "execution_id": "exec-1",
        "tags": [],
        "chip_id": "chip-1",
        "qid": "0",
    }
    values.update(fields)
    TaskResultHistoryDocument(**values).save()


def _evaluation(evaluation_id: str, task_id: str, *, requested_at: datetime) -> None:
    EvaluationDocument(
        evaluation_id=evaluation_id,
        run_id="run-1",
        project_id=PROJECT,
        chip_id="chip-1",
        task_id=task_id,
        task_name="CheckRabi",
        qid="0",
        execution_id="exec-1",
        requested_at=requested_at,
    ).insert()


def test_an_operation_resolves_by_flow_run_or_execution_id(init_db: Any) -> None:
    _execution("exec-1", flow_run_id="flow-1")
    _execution("exec-2")
    _execution("exec-3", flow_run_id="flow-3", project_id="proj-2")
    repo = MongoAgentSessionEvidenceRepository()

    by_flow = repo.find_execution_of_operation(PROJECT, "flow-1")
    by_id = repo.find_execution_of_operation(PROJECT, "exec-2")

    assert by_flow is not None
    assert by_flow.execution_id == "exec-1"
    assert by_id is not None
    assert by_id.execution_id == "exec-2"
    assert repo.find_execution_of_operation(PROJECT, "flow-3") is None


def test_the_latest_result_and_its_evaluations_are_read(init_db: Any) -> None:
    _result("t-early", end_at=BASE)
    _result("t-late", end_at=BASE + timedelta(minutes=1))
    _result("t-other", end_at=BASE + timedelta(minutes=2), qid="1")
    _evaluation("ev-2", "t-late", requested_at=BASE + timedelta(minutes=2))
    _evaluation("ev-1", "t-late", requested_at=BASE + timedelta(minutes=1))
    _evaluation("ev-3", "t-early", requested_at=BASE)
    repo = MongoAgentSessionEvidenceRepository()

    latest = repo.latest_task_result(PROJECT, "exec-1", "CheckRabi", "0")

    assert latest is not None
    assert latest.task_id == "t-late"
    assert [e.evaluation_id for e in repo.list_evaluations_of_task(PROJECT, "t-late")] == [
        "ev-1",
        "ev-2",
    ]
    assert [
        e.evaluation_id for e in repo.list_evaluations_of_tasks(PROJECT, ["t-late", "t-early"])
    ] == ["ev-3", "ev-1", "ev-2"]


def test_batched_execution_reads_match_flow_runs_and_chip(init_db: Any) -> None:
    _execution("exec-1", flow_run_id="flow-1")
    _execution("exec-2")
    _execution("exec-3", chip_id="chip-2")
    repo = MongoAgentSessionEvidenceRepository()

    of_actions = repo.list_executions_of_actions(PROJECT, ["flow-1"], ["exec-2"])
    on_chip = repo.list_executions_on_chip(PROJECT, "chip-1", ["exec-1", "exec-3"])

    assert sorted(e.execution_id for e in of_actions) == ["exec-1", "exec-2"]
    assert [e.execution_id for e in on_chip] == ["exec-1"]


def test_batched_result_reads_order_by_end_time(init_db: Any) -> None:
    _result("t-b", end_at=BASE)
    _result("t-a", end_at=BASE)
    _result("t-first", end_at=BASE - timedelta(minutes=1))
    _result("t-elsewhere", end_at=BASE, chip_id="chip-2")
    _result("t-other-exec", end_at=BASE, execution_id="exec-2")
    repo = MongoAgentSessionEvidenceRepository()

    all_results = repo.list_task_results_of_executions(PROJECT, ["exec-1"])
    on_chip = repo.list_task_results_on_chip(PROJECT, "chip-1", ["exec-1"])

    assert all_results[0].task_id == "t-first"
    assert sorted(r.task_id for r in all_results) == ["t-a", "t-b", "t-elsewhere", "t-first"]
    assert [r.task_id for r in on_chip] == ["t-first", "t-a", "t-b"]
