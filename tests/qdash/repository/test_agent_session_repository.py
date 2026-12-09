"""Tests for the agent session repository's session reads, fenced updates, and Slack leases."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_session import (
    AgentDecisionNextAction,
    AgentInterventionReason,
    AgentInterventionStatus,
    AgentNotificationStatus,
    AgentSessionLifecycleEvent,
    AgentSessionNotification,
    AgentSessionPolicy,
    AgentSessionStatus,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.agent_session import (
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.chip import ChipDocument
from qdash.repository.agent_intervention import MongoAgentInterventionRepository
from qdash.repository.agent_session import DuplicateRecordError, MongoAgentSessionRepository
from qdash.repository.chip import MongoChipRepository

PROJECT = "proj-1"
SESSION = "s-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _session_doc(session_id: str = SESSION, **fields: Any) -> AgentSessionDocument:
    values: dict[str, Any] = {
        "session_id": session_id,
        "project_id": PROJECT,
        "chip_id": "chip-1",
        "created_by": "owner",
        "policy": AgentSessionPolicy(qids=["0"], allowed_tasks=["CheckRabi"]),
        "expires_at": BASE + timedelta(hours=1),
    }
    values.update(fields)
    return AgentSessionDocument(**values)


def _session(session_id: str = SESSION, **fields: Any) -> AgentSessionDocument:
    doc = _session_doc(session_id, **fields)
    doc.insert()
    return doc


def _raw(session_id: str = SESSION) -> dict[str, Any]:
    raw = AgentSessionDocument.get_collection().find_one({"session_id": session_id})
    assert raw is not None
    return raw


def test_find_is_scoped_to_the_project(init_db: Any) -> None:
    _session()
    repo = MongoAgentSessionRepository()

    assert repo.find(PROJECT, SESSION) is not None
    assert repo.find("proj-2", SESSION) is None
    assert repo.find_in_any_project(SESSION) is not None


def test_insert_runs_on_duplicate_and_reraises(init_db: Any) -> None:
    _session()
    repo = MongoAgentSessionRepository()
    released: list[str] = []

    with pytest.raises(DuplicateKeyError):
        repo.insert(_session_doc(), on_duplicate=lambda: released.append("released"))

    assert released == ["released"]


def test_set_fields_and_pass_gate_are_conditional(init_db: Any) -> None:
    _session()
    repo = MongoAgentSessionRepository()

    assert not repo.set_fields(PROJECT, SESSION, {"status": "expired"}, expect={"status": "x"})
    assert repo.set_fields(PROJECT, SESSION, {"status": "expired"}, expect={"status": "active"})
    assert not repo.pass_gate(PROJECT, SESSION, expect={"status": "active"}, at=BASE)
    repo.set_fields(PROJECT, SESSION, {"status": "active"})
    assert repo.pass_gate(PROJECT, SESSION, expect={"status": "active"}, at=BASE)
    assert _raw()["execution_gate_at"] is not None


def test_advance_state_takes_custom_increments(init_db: Any) -> None:
    _session(state_version=2, action_count=1)
    repo = MongoAgentSessionRepository()

    assert repo.advance_state(
        PROJECT,
        SESSION,
        expect={"state_version": 2},
        fields={"updated_at": BASE},
        increments={"state_version": 1, "action_count": 1},
    )

    raw = _raw()
    assert (raw["state_version"], raw["action_count"]) == (3, 2)


def test_list_newest_filters_and_bounds(init_db: Any) -> None:
    _session("s-1", created_at=BASE, chip_id="chip-1")
    _session("s-2", created_at=BASE + timedelta(minutes=1), chip_id="chip-1")
    _session("s-3", created_at=BASE + timedelta(minutes=2), chip_id="chip-2")
    _session("s-4", created_at=BASE + timedelta(minutes=3), status=AgentSessionStatus.COMPLETED)
    repo = MongoAgentSessionRepository()

    newest = repo.list_newest(PROJECT, chip_id=None, created_by=None, statuses=None, limit=2)
    on_chip = repo.list_newest(PROJECT, chip_id="chip-1", created_by="", statuses=set(), limit=9)
    active = repo.list_newest(PROJECT, chip_id="", created_by="owner", statuses={"active"}, limit=9)

    assert [d.session_id for d in newest] == ["s-4", "s-3"]
    assert [d.session_id for d in on_chip] == ["s-4", "s-2", "s-1"]
    assert [d.session_id for d in active] == ["s-3", "s-2", "s-1"]


def test_list_covering_and_overdue(init_db: Any) -> None:
    started = AgentSessionNotification(event=AgentSessionLifecycleEvent.STARTED)
    _session("s-1", status=AgentSessionStatus.WAITING_FOR_HUMAN, start_notification=started)
    _session("s-2", status=AgentSessionStatus.WAITING_FOR_HUMAN, created_by="other")
    _session("s-3", expires_at=BASE + timedelta(days=1), start_notification=started)
    repo = MongoAgentSessionRepository()

    covering = repo.list_covering(PROJECT, "chip-1", "owner", ["0"], status="waiting_for_human")
    overdue = repo.list_overdue(
        statuses=("active", "waiting_for_human"), at=BASE + timedelta(hours=2), limit=9
    )

    assert [d.session_id for d in covering] == ["s-1"]
    assert [d.session_id for d in overdue] == ["s-1"]


def test_list_decisions_is_oldest_first(init_db: Any) -> None:
    for slot, (decision_id, minutes) in enumerate((("d-2", 1), ("d-1", 0))):
        AgentDecisionDocument(
            decision_id=decision_id,
            project_id=PROJECT,
            session_id=SESSION,
            chip_id="chip-1",
            idempotency_key=decision_id,
            request_hash="h",
            recorded_by="owner",
            recorded_at=BASE + timedelta(minutes=minutes),
            session_status_at_record="active",
            session_state_version_at_record=0,
            interpretation="",
            next_action=AgentDecisionNextAction.NEXT_TASK,
            quota_slot=slot,
        ).insert()

    decisions = MongoAgentSessionRepository().list_decisions(PROJECT, SESSION)

    assert [d.decision_id for d in decisions] == ["d-1", "d-2"]


def test_a_notification_is_leased_once_and_finished(init_db: Any) -> None:
    pending = AgentSessionNotification(
        event=AgentSessionLifecycleEvent.STARTED, status=AgentNotificationStatus.PENDING
    )
    _session(start_notification=pending)
    repo = MongoAgentSessionRepository()
    at = BASE + timedelta(minutes=1)

    assert [d.session_id for d in repo.list_due_notifications("start_notification", at=at, limit=9)]
    assert repo.lease_notification(
        SESSION, "start_notification", at=at, lease_until=at + timedelta(minutes=1)
    )
    assert not repo.lease_notification(
        SESSION, "start_notification", at=at, lease_until=at + timedelta(minutes=1)
    )
    assert repo.list_due_notifications("start_notification", at=at, limit=9) == []
    repo.finish_notification(SESSION, "start_notification", {"status": "sent"})

    stored = _raw()["start_notification"]
    assert (stored["status"], stored["attempts"], stored["lease_until"]) == ("sent", 1, None)


def test_disable_notification_leaves_a_sent_message(init_db: Any) -> None:
    sent = AgentSessionNotification(
        event=AgentSessionLifecycleEvent.STARTED, status=AgentNotificationStatus.SENT
    )
    pending = AgentSessionNotification(
        event=AgentSessionLifecycleEvent.COMPLETED, status=AgentNotificationStatus.PENDING
    )
    _session(start_notification=sent, end_notification=pending)
    repo = MongoAgentSessionRepository()

    repo.disable_notification(SESSION, "start_notification")
    repo.disable_notification(SESSION, "end_notification")

    raw = _raw()
    assert raw["start_notification"]["status"] == "sent"
    assert raw["end_notification"]["status"] == "disabled"


def _intervention_raw(intervention_id: str, **fields: Any) -> dict[str, Any]:
    doc = AgentInterventionDocument(
        intervention_id=intervention_id,
        project_id=PROJECT,
        session_id=SESSION,
        chip_id="chip-1",
        idempotency_key=f"key-{intervention_id}",
        request_hash="",
        created_by="agent",
        reason=AgentInterventionReason.AGENT_REQUEST,
        summary="summary",
        question="question",
        session_status_at_open=AgentSessionStatus.ACTIVE,
        session_state_version_at_open=0,
        **fields,
    )
    return doc.model_dump(mode="json", exclude={"id", "revision_id"})


def test_intervention_raw_insert_and_session_counts(init_db: Any) -> None:
    repo = MongoAgentInterventionRepository()
    repo.insert_raw_if_absent(_intervention_raw("i-1"))
    repo.insert_raw_if_absent({**_intervention_raw("i-1"), "summary": "replayed"})
    repo.insert_raw_if_absent(_intervention_raw("i-2", status=AgentInterventionStatus.DISCARDED))

    with pytest.raises(DuplicateRecordError):
        repo.insert_raw_if_absent({**_intervention_raw("i-3"), "idempotency_key": "key-i-1"})

    stored = repo.list_for_session(PROJECT, SESSION, newest_first=False)
    assert sorted(i.intervention_id for i in stored) == ["i-1", "i-2"]
    assert next(i for i in stored if i.intervention_id == "i-1").summary == "summary"
    assert repo.count_kept_by_session_id(SESSION) == 1


def test_chip_exists_is_scoped_to_the_project(init_db: Any) -> None:
    ChipDocument(
        project_id=PROJECT,
        chip_id="chip-1",
        username="alice",
        size=64,
        topology_id="square-lattice-mux-64",
        system_info=SystemInfoModel(),
    ).insert()
    repo = MongoChipRepository()

    assert repo.exists(PROJECT, "chip-1")
    assert not repo.exists("proj-2", "chip-1")
    assert not repo.exists(PROJECT, "chip-2")
