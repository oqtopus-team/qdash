"""Tests for the agent intervention repository and the session updates an intervention makes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_session import (
    AgentActionDecision,
    AgentActionType,
    AgentForumThreadStatus,
    AgentInterventionForumThread,
    AgentInterventionReason,
    AgentInterventionStatus,
    AgentNotificationDelivery,
    AgentNotificationStatus,
    AgentSessionPolicy,
    AgentSessionStatus,
)
from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.repository.agent_intervention import MongoAgentInterventionRepository
from qdash.repository.agent_session import MongoAgentSessionRepository

PROJECT = "proj-1"
SESSION = "s-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _intervention(intervention_id: str, **fields: Any) -> AgentInterventionDocument:
    values: dict[str, Any] = {
        "intervention_id": intervention_id,
        "project_id": PROJECT,
        "session_id": SESSION,
        "chip_id": "chip-1",
        "idempotency_key": f"key-{intervention_id}",
        "request_hash": "",
        "created_by": "agent",
        "reason": AgentInterventionReason.AGENT_REQUEST,
        "summary": "summary",
        "question": "question",
        "session_status_at_open": AgentSessionStatus.ACTIVE,
        "session_state_version_at_open": 0,
    }
    values.update(fields)
    return AgentInterventionDocument(**values)


def _stored(intervention_id: str, **fields: Any) -> AgentInterventionDocument:
    doc = _intervention(intervention_id, **fields)
    doc.insert()
    return doc


def _raw(intervention_id: str) -> dict[str, Any]:
    raw = AgentInterventionDocument.get_collection().find_one({"intervention_id": intervention_id})
    assert raw is not None
    return raw


def test_session_reads_stay_in_the_session(init_db: Any) -> None:
    _stored("i-1", created_at=BASE)
    _stored("i-2", created_at=BASE + timedelta(minutes=1), previous_intervention_id="i-1")
    _stored("i-3", session_id="s-2")
    repo = MongoAgentInterventionRepository()

    assert [d.intervention_id for d in repo.list_for_session(PROJECT, SESSION)] == ["i-2", "i-1"]
    assert repo.find_in_session(PROJECT, SESSION, "i-3") is None
    assert repo.find_in_session("proj-2", SESSION, "i-1") is None
    assert repo.find_in_session(PROJECT, SESSION, "i-2", previous_intervention_id="i-1")
    assert repo.find_in_session(PROJECT, SESSION, "i-2", previous_intervention_id="i-9") is None
    found = repo.find_by_key(PROJECT, SESSION, "key-i-1")
    assert found is not None
    assert found.intervention_id == "i-1"
    assert repo.find("i-3") is not None


def test_insert_or_stored_returns_the_record_stored_first_under_the_key(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    first = _intervention("i-1")
    assert repo.insert_or_stored(first) is first

    stored = repo.insert_or_stored(_intervention("i-2", idempotency_key="key-i-1"))

    assert stored.intervention_id == "i-1"
    assert repo.find("i-2") is None


def test_insert_or_stored_reraises_a_collision_on_another_key(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored("i-1")

    with pytest.raises(DuplicateKeyError):
        repo.insert_or_stored(_intervention("i-1", idempotency_key="other"))


def test_append_event_keeps_only_the_latest_events(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored("i-1")

    for index in range(3):
        repo.append_event("i-1", {"at": BASE, "actor": "a", "kind": f"k{index}"}, keep=2)

    assert [event["kind"] for event in _raw("i-1")["events"]] == ["k1", "k2"]


def test_status_and_response_writes_are_conditional(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored("i-1")

    assert repo.claim_response("i-1", {"response_id": "r-1"}, at=BASE)
    assert not repo.claim_response("i-1", {"response_id": "r-2"}, at=BASE)
    assert _raw("i-1")["status"] == AgentInterventionStatus.RESPONDING.value

    repo.set_for_response("i-1", "r-other", {"status": "open"})
    assert _raw("i-1")["status"] == "responding"
    repo.set_for_response("i-1", "r-1", {"status": "open"}, status="resumed")
    assert _raw("i-1")["status"] == "responding"
    repo.set_for_response("i-1", "r-1", {"status": "resume_authorized"}, status="responding")
    assert _raw("i-1")["status"] == "resume_authorized"

    assert not repo.set_from_status("i-1", "open", {"status": "stopped"})
    assert repo.set_from_status("i-1", "resume_authorized", {"status": "resumed"})

    repo.record_resume_outcome("i-1", {"transition": "first"}, at=BASE)
    repo.record_resume_outcome("i-1", {"transition": "second"}, at=BASE)
    assert _raw("i-1")["resume_outcome"] == {"transition": "first"}


def test_list_in_statuses_filters_the_session(init_db: Any) -> None:
    _stored("i-1")
    _stored("i-2", status=AgentInterventionStatus.STOPPED)
    _stored("i-3", session_id="s-2")

    docs = MongoAgentInterventionRepository().list_in_statuses(PROJECT, SESSION, ["open"])

    assert [doc.intervention_id for doc in docs] == ["i-1"]


def test_notification_lease_is_taken_once_while_it_runs(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored(
        "i-1",
        notification=AgentNotificationDelivery(
            status=AgentNotificationStatus.PENDING, next_attempt_at=BASE
        ),
    )
    lease_until = BASE + timedelta(minutes=2)

    assert [d.intervention_id for d in repo.list_due_notifications(at=BASE, limit=10)] == ["i-1"]
    assert repo.lease_notification("i-1", at=BASE, lease_until=lease_until, explicit=False)
    assert not repo.lease_notification("i-1", at=BASE, lease_until=lease_until, explicit=False)
    assert repo.list_due_notifications(at=BASE, limit=10) == []
    raw = _raw("i-1")["notification"]
    assert (raw["status"], raw["attempts"]) == ("sending", 1)
    # The lease ran out: another attempt may take it.
    after = lease_until + timedelta(seconds=1)
    assert repo.lease_notification("i-1", at=after, lease_until=after, explicit=False)

    repo.set_notification("i-1", {"status": "failed", "lease_until": None})
    assert not repo.lease_notification("i-1", at=after, lease_until=after, explicit=False)
    assert repo.lease_notification("i-1", at=after, lease_until=after, explicit=True)


def test_disable_notification_leaves_a_sent_delivery(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored("i-1", notification=AgentNotificationDelivery(status=AgentNotificationStatus.PENDING))
    _stored("i-2", notification=AgentNotificationDelivery(status=AgentNotificationStatus.SENT))

    repo.disable_notification("i-1")
    repo.disable_notification("i-2")

    assert _raw("i-1")["notification"]["status"] == "disabled"
    assert _raw("i-2")["notification"]["status"] == "sent"


def test_forum_thread_outcome_is_fenced_by_its_attempt(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    _stored("i-1", forum_thread=AgentInterventionForumThread(next_attempt_at=BASE))
    lease_until = BASE + timedelta(minutes=2)

    assert [d.intervention_id for d in repo.list_due_forum_threads(at=BASE, limit=5)] == ["i-1"]
    assert repo.lease_forum_thread("i-1", at=BASE, lease_until=lease_until) == 1
    assert repo.lease_forum_thread("i-1", at=BASE, lease_until=lease_until) is None
    after = lease_until + timedelta(seconds=1)
    assert repo.lease_forum_thread("i-1", at=after, lease_until=after) == 2

    assert not repo.finish_forum_thread("i-1", 1, {"status": "created"})
    assert repo.finish_forum_thread("i-1", 2, {"status": AgentForumThreadStatus.CREATED.value})
    raw = _raw("i-1")["forum_thread"]
    assert (raw["status"], raw["lease_until"]) == ("created", None)


def test_advance_state_applies_only_to_the_expected_state(init_db: Any) -> None:
    AgentSessionDocument.get_collection().insert_one(
        {"project_id": PROJECT, "session_id": SESSION, "status": "active", "state_version": 3}
    )
    repo = MongoAgentSessionRepository()

    assert not repo.advance_state(
        PROJECT, SESSION, expect={"state_version": 2}, fields={"status": "cancelled"}
    )
    assert repo.advance_state(
        PROJECT, SESSION, expect={"state_version": 3}, fields={"status": "waiting_for_human"}
    )

    raw = AgentSessionDocument.get_collection().find_one({"session_id": SESSION})
    assert raw is not None
    assert (raw["status"], raw["state_version"]) == ("waiting_for_human", 4)


def _action(action_id: str, action_type: AgentActionType, **fields: Any) -> None:
    values: dict[str, Any] = {
        "action_id": action_id,
        "session_id": SESSION,
        "project_id": PROJECT,
        "idempotency_key": action_id,
        "request_hash": "h",
        "action_type": action_type,
        "decision": AgentActionDecision.AUTHORIZED,
        "reason": "",
        "state_version_before": 0,
        "state_version_after": 1,
    }
    values.update(fields)
    AgentActionDocument(**values).insert()


def test_session_action_reads_stay_in_the_session(init_db: Any) -> None:
    _action("a-1", AgentActionType.RUN_TASK)
    _action("a-2", AgentActionType.REQUEST_HUMAN)
    _action("a-3", AgentActionType.RUN_TASK, session_id="s-2")
    _action("a-4", AgentActionType.RUN_TASK, project_id="proj-2")
    repo = MongoAgentSessionRepository()

    by_ids = repo.list_actions_by_ids(PROJECT, SESSION, {"a-1", "a-2", "a-3", "a-4"})
    run_tasks = repo.list_actions_of_type(PROJECT, SESSION, AgentActionType.RUN_TASK.value)

    assert sorted(a.action_id for a in by_ids) == ["a-1", "a-2"]
    assert [a.action_id for a in run_tasks] == ["a-1"]


def _session(session_id: str, **fields: Any) -> None:
    AgentSessionDocument(
        session_id=session_id,
        project_id=PROJECT,
        chip_id="chip-1",
        created_by="owner",
        policy=AgentSessionPolicy(qids=["0"], allowed_tasks=["CheckRabi"]),
        expires_at=BASE + timedelta(hours=1),
        **fields,
    ).insert()


def test_list_with_pending_intervention_is_bounded(init_db: Any) -> None:
    pending = {"intervention": {"intervention_id": "i-1"}, "action": None}
    _session("s-1", pending_intervention=pending)
    _session("s-2", pending_intervention=pending)
    _session("s-3")
    sessions = MongoAgentSessionRepository()

    assert len(sessions.list_with_pending_intervention(limit=1)) == 1
    found = sessions.list_with_pending_intervention(limit=5)
    assert sorted(doc.session_id for doc in found) == ["s-1", "s-2"]
