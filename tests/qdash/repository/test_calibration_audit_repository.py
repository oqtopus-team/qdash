"""Tests for the audit reads of a calibration session and the shared decision ledger storage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_session import AgentDecisionNextAction
from qdash.datamodel.run import RunDispatchStatus, RunKind
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository import calibration_audit, decision_ledger
from qdash.repository.calibration_pipeline_plan import (
    CalibrationPipelinePlanRecord,
    PlanAlreadyRecorded,
    insert_plan,
)
from qdash.repository.calibration_session import CalibrationDecisionRecord
from qdash.repository.run_dispatch import RunRecord

BASE = datetime(2026, 12, 1, tzinfo=UTC)
SCOPE = {"project_id": "proj-1", "calibration_session_id": "cs-1"}


def _decision(decision_id: str, *, slot: int, key: str | None = None) -> CalibrationDecisionRecord:
    return CalibrationDecisionRecord(
        decision_id=decision_id,
        project_id="proj-1",
        calibration_session_id="cs-1",
        chip_id="chip-1",
        idempotency_key=key or f"key-{decision_id}",
        request_hash="hash",
        recorded_by="alice",
        recorded_at=BASE + timedelta(minutes=slot),
        session_status_at_record="open",
        interpretation="why",
        next_action=AgentDecisionNextAction.REQUEST_HUMAN,
        quota_slot=slot,
    )


def _run(run_id: str, *, minutes: int, run_kind: RunKind = RunKind.WORKFLOW) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        project_id="proj-1",
        calibration_session_id="cs-1",
        chip_id="chip-1",
        run_kind=run_kind,
        idempotency_key=f"key-{run_id}",
        request_hash="hash",
        requested_by="alice",
        requested_at=BASE + timedelta(minutes=minutes),
        status=RunDispatchStatus.DISPATCHED,
        dispatch_token=f"token-{run_id}",
    )


def test_session_reads_order_records_and_leave_agent_actions_out(init_db: Any) -> None:
    _run("run-b", minutes=1).insert()
    _run("run-a", minutes=1).insert()
    _run("run-action", minutes=0, run_kind=RunKind.AGENT_ACTION).insert()
    _decision("d-2", slot=1).insert()
    _decision("d-1", slot=0).insert()
    AgentSessionDocument.get_collection().insert_one({**SCOPE, "session_id": "agent-1"})

    runs = calibration_audit.list_audited_runs("proj-1", "cs-1")
    decisions = calibration_audit.list_decisions("proj-1", "cs-1")

    assert [run.run_id for run in runs] == ["run-a", "run-b"]
    assert [d.decision_id for d in decisions] == ["d-1", "d-2"]
    assert calibration_audit.count_children("proj-1", "cs-1") == {
        "pipeline_runs": 2,
        "agent_sessions": 1,
        "decisions": 2,
    }
    found = calibration_audit.find_decision("proj-1", "cs-1", "d-2")
    assert found is not None
    assert found.quota_slot == 1
    assert calibration_audit.find_decision("proj-1", "cs-2", "d-2") is None


def test_task_reads_are_projected_and_skipped_without_anything_to_read(init_db: Any) -> None:
    TaskResultHistoryDocument.get_collection().insert_many(
        [
            {
                "project_id": "proj-1",
                "chip_id": "chip-1",
                "task_id": "t-2",
                "execution_id": "exec-1",
                "start_at": BASE + timedelta(minutes=1),
                "username": "alice",
            },
            {
                "project_id": "proj-1",
                "chip_id": "chip-1",
                "task_id": "t-1",
                "execution_id": "exec-1",
                "start_at": BASE,
            },
            {"project_id": "proj-1", "chip_id": "chip-2", "task_id": "t-cited"},
            {"project_id": "proj-2", "chip_id": "chip-1", "task_id": "t-foreign"},
        ]
    )

    session_tasks = calibration_audit.list_session_tasks(
        "proj-1", "chip-1", execution_ids=["exec-1"], task_ids=["t-cited"]
    )
    cited = calibration_audit.list_project_tasks("proj-1", ["t-cited", "t-foreign"])

    assert [t["task_id"] for t in session_tasks] == ["t-1", "t-2"]
    assert "username" not in session_tasks[1]
    assert [t["task_id"] for t in cited] == ["t-cited"]
    assert (
        calibration_audit.list_session_tasks("proj-1", "chip-1", execution_ids=[], task_ids=[])
        == []
    )
    assert calibration_audit.list_run_executions("proj-1", "chip-1", [], ["flow-1"]) == []


def test_run_executions_keep_the_step_index(init_db: Any) -> None:
    ExecutionHistoryDocument.get_collection().insert_one(
        {
            "project_id": "proj-1",
            "chip_id": "chip-1",
            "execution_id": "exec-1",
            "name": "not projected",
            "note": {"calibration_run_id": "run-1", "step_index": 2, "other": 1},
        }
    )

    (execution,) = calibration_audit.list_run_executions("proj-1", "chip-1", ["run-1"], [])

    assert execution == {
        "execution_id": "exec-1",
        "note": {"calibration_run_id": "run-1", "step_index": 2},
    }


def test_decision_ledger_storage_finds_by_key_and_reports_a_taken_slot(init_db: Any) -> None:
    assert decision_ledger.next_quota_slot(CalibrationDecisionRecord, SCOPE) == 0
    assert decision_ledger.insert_unique(_decision("d-1", slot=0, key="k-1"))
    assert decision_ledger.insert_unique(_decision("d-2", slot=4, key="k-2"))

    assert decision_ledger.next_quota_slot(CalibrationDecisionRecord, SCOPE) == 5
    found = decision_ledger.find_by_key(CalibrationDecisionRecord, SCOPE, "k-2")
    assert found is not None
    assert found.decision_id == "d-2"
    assert decision_ledger.find_by_key(CalibrationDecisionRecord, SCOPE, "k-x") is None
    # A concurrent recording that took the same slot is refused by the unique index.
    assert not decision_ledger.insert_unique(_decision("d-3", slot=4, key="k-3"))


def test_a_plan_with_a_taken_creation_scope_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The plan collection's TTL index is exercised by the plan route tests; here only the
    # translation of the unique index's refusal is pinned.
    def refuse(_self: object) -> None:
        raise DuplicateKeyError("plan_creation_scope_unique")

    monkeypatch.setattr(CalibrationPipelinePlanRecord, "insert", refuse)
    plan = CalibrationPipelinePlanRecord.model_construct(plan_id="cpp-2")

    with pytest.raises(PlanAlreadyRecorded, match="cpp-2"):
        insert_plan(plan)
