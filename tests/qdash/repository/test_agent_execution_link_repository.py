"""Tests for the projected reads that link agent sessions to their dispatched executions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from qdash.dbmodel.calibration.agent_session import AgentActionDocument, AgentSessionDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.repository.agent_execution_link import MongoAgentExecutionLinkRepository

PROJECT = "proj-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _action(action_id: str, session_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "action_id": action_id,
        "session_id": session_id,
        "project_id": PROJECT,
        "idempotency_key": action_id,
        "quota_slot": action_id,
        "action_type": "run_task",
        "decision": "authorized",
        "operation_id": None,
        "execution_id": None,
        "reason": "not projected",
        **fields,
    }


def test_session_reads_are_scoped_and_projected(init_db: Any) -> None:
    AgentSessionDocument.get_collection().insert_many(
        [
            {
                "project_id": PROJECT,
                "chip_id": "chip-1",
                "session_id": "s-1",
                "status": "active",
                "created_at": BASE,
                "policy": {"qids": ["0"]},
            },
            {"project_id": PROJECT, "chip_id": "chip-2", "session_id": "s-2", "status": "active"},
            {"project_id": "proj-2", "chip_id": "chip-1", "session_id": "s-3", "status": "active"},
        ]
    )
    repo = MongoAgentExecutionLinkRepository()

    sessions = repo.list_chip_sessions(PROJECT, "chip-1")
    # Only the link fields are read: no ``_id``, project, or policy.
    assert [sorted(s) for s in sessions] == [["created_at", "session_id", "status"]]
    assert sessions[0]["session_id"] == "s-1"
    assert [s["session_id"] for s in repo.list_sessions(PROJECT, "chip-1", ["s-1", "s-2"])] == [
        "s-1"
    ]
    assert repo.find_session_status(PROJECT, "s-2") == {"status": "active"}
    assert repo.find_session_status(PROJECT, "s-3") is None


def test_action_reads_keep_authorized_measurements_only(init_db: Any) -> None:
    AgentActionDocument.get_collection().insert_many(
        [
            _action("a-1", "s-1", operation_id="flow-1"),
            _action("a-2", "s-1", execution_id="exec-2"),
            _action("a-3", "s-1"),
            _action("a-4", "s-1", operation_id="flow-4", decision="denied"),
            _action("a-5", "s-1", operation_id="flow-5", action_type="request_human"),
            _action("a-6", "s-2", operation_id="flow-6"),
        ]
    )
    repo = MongoAgentExecutionLinkRepository()

    dispatching = repo.list_dispatching_actions(PROJECT, ["s-1"])
    naming = repo.list_actions_naming(PROJECT, operation_ids=["flow-6"], execution_id="exec-2")

    assert sorted(a["action_id"] for a in dispatching) == ["a-1", "a-2"]
    assert "reason" not in dispatching[0]
    assert sorted(a["action_id"] for a in naming) == ["a-2", "a-6"]


def test_execution_reads_match_flow_runs_and_ids_on_the_right_chips(init_db: Any) -> None:
    ExecutionHistoryDocument.get_collection().insert_many(
        [
            {
                "project_id": PROJECT,
                "chip_id": "chip-1",
                "execution_id": "exec-1",
                "note": {"flow_run_id": "flow-1", "other": "x"},
                "status": "completed",
                "name": "not projected",
            },
            {"project_id": PROJECT, "chip_id": "chip-1", "execution_id": "exec-2"},
            {
                "project_id": PROJECT,
                "chip_id": "chip-2",
                "execution_id": "exec-3",
                "note": {"flow_run_id": "flow-3"},
            },
            {"project_id": "proj-2", "chip_id": "chip-1", "execution_id": "exec-4"},
        ]
    )
    repo = MongoAgentExecutionLinkRepository()

    on_chip = repo.list_chip_executions(PROJECT, "chip-1", ["flow-1", "flow-3"], ["exec-2"])
    elsewhere = repo.list_executions_elsewhere(PROJECT, "chip-1", ["flow-3", "exec-1", "exec-4"])

    assert sorted(e["execution_id"] for e in on_chip) == ["exec-1", "exec-2"]
    first = next(e for e in on_chip if e["execution_id"] == "exec-1")
    assert first == {
        "execution_id": "exec-1",
        "note": {"flow_run_id": "flow-1"},
        "status": "completed",
    }
    assert [dict(e) for e in elsewhere] == [
        {"execution_id": "exec-3", "note": {"flow_run_id": "flow-3"}}
    ]
