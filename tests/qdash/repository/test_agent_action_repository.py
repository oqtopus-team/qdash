"""Tests for the agent action repository: session reads and the dispatch reservation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.calibration.agent_session import AgentActionDocument
from qdash.repository.agent_action import MongoAgentActionRepository
from qdash.repository.agent_session import DuplicateRecordError

PROJECT = "proj-1"
SESSION = "s-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _action(action_id: str, **fields: Any) -> AgentActionDocument:
    values: dict[str, Any] = {
        "action_id": action_id,
        "session_id": SESSION,
        "project_id": PROJECT,
        "idempotency_key": f"key-{action_id}",
        "request_hash": "h",
        "action_type": AgentActionType.RUN_TASK,
        "decision": AgentActionDecision.AUTHORIZED,
        "reason": "",
        "state_version_before": 0,
        "state_version_after": 1,
    }
    values.update(fields)
    doc = AgentActionDocument(**values)
    doc.insert()
    return doc


def _raw(action_id: str) -> dict[str, Any]:
    raw = AgentActionDocument.get_collection().find_one({"action_id": action_id})
    assert raw is not None
    return raw


def test_reads_stay_in_the_session_and_project(init_db: Any) -> None:
    _action("a-2", created_at=BASE + timedelta(minutes=1))
    _action("a-1", created_at=BASE)
    _action("a-3", session_id="s-2")
    _action("a-4", project_id="proj-2")
    repo = MongoAgentActionRepository()

    assert [a.action_id for a in repo.list_for_session(PROJECT, SESSION)] == ["a-1", "a-2"]
    assert repo.find(PROJECT, SESSION, "a-3") is None
    assert repo.find(PROJECT, SESSION, "a-1") is not None
    found = repo.find_by_key(PROJECT, SESSION, "key-a-2")
    assert found is not None
    assert found.action_id == "a-2"
    by_id = repo.find_by_id("a-4")
    assert by_id is not None
    assert by_id.project_id == "proj-2"


def test_run_task_lists_filter_type_decision_and_status(init_db: Any) -> None:
    _action("a-1", created_at=BASE + timedelta(minutes=2), execution_status="queued")
    _action("a-2", created_at=BASE + timedelta(minutes=1), execution_status="completed")
    _action("a-3", decision=AgentActionDecision.REJECTED)
    _action("a-4", action_type=AgentActionType.REQUEST_HUMAN)
    repo = MongoAgentActionRepository()

    authorized = repo.list_authorized_run_tasks(PROJECT, SESSION)
    unsettled = repo.list_unsettled_run_tasks(PROJECT, SESSION, settled={"completed"})
    by_session = repo.list_authorized_by_session_id(SESSION)

    assert [a.action_id for a in authorized] == ["a-2", "a-1"]
    assert [a.action_id for a in unsettled] == ["a-1"]
    assert sorted(a.action_id for a in by_session) == ["a-1", "a-2", "a-4"]


def test_insert_raw_if_absent_keeps_an_existing_record(init_db: Any) -> None:
    _action("a-1", reason="stored")
    repo = MongoAgentActionRepository()

    repo.insert_raw_if_absent({"action_id": "a-1", "reason": "replayed"})

    assert _raw("a-1")["reason"] == "stored"


def test_insert_raw_if_absent_reports_a_key_held_by_another_record(init_db: Any) -> None:
    _action("a-1")
    repo = MongoAgentActionRepository()

    with pytest.raises(DuplicateRecordError):
        repo.insert_raw_if_absent(
            {
                "action_id": "a-2",
                "project_id": PROJECT,
                "session_id": SESSION,
                "idempotency_key": "key-a-1",
            }
        )
    assert AgentActionDocument.get_collection().find_one({"action_id": "a-2"}) is None


def test_set_execution_records_the_resolved_execution(init_db: Any) -> None:
    _action("a-1")
    MongoAgentActionRepository().set_execution(
        "a-1", execution_id="exec-1", execution_status="running"
    )

    raw = _raw("a-1")
    assert (raw["execution_id"], raw["execution_status"]) == ("exec-1", "running")


def test_dispatch_reservation_is_fenced_by_its_token(init_db: Any) -> None:
    _action("a-1")
    repo = MongoAgentActionRepository()

    assert repo.reserve_dispatch(PROJECT, SESSION, "a-1", token="t-1", at=BASE)
    assert not repo.reserve_dispatch(PROJECT, SESSION, "a-1", token="t-2", at=BASE)
    assert not repo.confirm_dispatch("a-1", "t-2")
    assert repo.confirm_dispatch("a-1", "t-1")
    # A confirmed reservation is no longer released.
    repo.release_dispatch("a-1", "t-1")
    assert _raw("a-1")["execution_status"] == "dispatching"

    repo.set_for_dispatch("a-1", "t-2", {"execution_status": "failed"})
    repo.set_for_dispatch("a-1", "t-1", {"execution_status": "queued", "metadata.x": "y"})

    raw = _raw("a-1")
    assert (raw["execution_status"], raw["metadata"]["x"]) == ("queued", "y")


def test_an_unconfirmed_reservation_is_released(init_db: Any) -> None:
    _action("a-1")
    repo = MongoAgentActionRepository()
    repo.reserve_dispatch(PROJECT, SESSION, "a-1", token="t-1", at=BASE)

    repo.release_dispatch("a-1", "t-1")

    raw = _raw("a-1")
    assert (raw["execution_status"], raw["dispatch_token"], raw["dispatch_confirmed"]) == (
        "not_started",
        None,
        None,
    )
    assert not repo.confirm_dispatch("a-1", "t-1")


def test_release_abandoned_dispatches_only_releases_old_unconfirmed_ones(init_db: Any) -> None:
    _action("a-old")
    _action("a-new")
    _action("a-confirmed")
    repo = MongoAgentActionRepository()
    repo.reserve_dispatch(PROJECT, SESSION, "a-old", token="t-1", at=BASE)
    repo.reserve_dispatch(PROJECT, SESSION, "a-new", token="t-2", at=BASE + timedelta(hours=1))
    repo.reserve_dispatch(PROJECT, SESSION, "a-confirmed", token="t-3", at=BASE)
    repo.confirm_dispatch("a-confirmed", "t-3")

    repo.release_abandoned_dispatches(
        PROJECT, SESSION, reserved_before=BASE + timedelta(minutes=30)
    )

    assert _raw("a-old")["execution_status"] == "not_started"
    assert _raw("a-new")["execution_status"] == "dispatching"
    assert _raw("a-confirmed")["execution_status"] == "dispatching"
