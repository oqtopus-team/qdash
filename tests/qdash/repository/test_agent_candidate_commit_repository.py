"""Tests for the candidate commit repository: reservations, backend applies, reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.dbmodel.calibration.agent_session import (
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
)
from qdash.repository.agent_candidate_commit import (
    CommitStatusRow,
    MongoAgentCandidateCommitRepository,
)

PROJECT = "proj-1"
SESSION = "s-1"
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _commit(commit_id: str, *, insert: bool = True, **fields: Any) -> AgentCandidateCommitDocument:
    values: dict[str, Any] = {
        "commit_id": commit_id,
        "session_id": SESSION,
        "action_id": "a-1",
        "project_id": PROJECT,
        "idempotency_key": f"key-{commit_id}",
        "request_hash": "h",
        "execution_id": "exec-1",
        "task_id": "task-1",
        "task_name": "CheckRabi",
        "chip_id": "chip-1",
        "qid": "0",
        "parameter_name": "rabi",
        "value": 1.0,
        "committed_by": "owner",
        "state_version_before": 0,
        "state_version_after": 1,
    }
    values.update(fields)
    doc = AgentCandidateCommitDocument(**values)
    if insert:
        doc.insert()
    return doc


def _set_commit(commit_id: str, **fields: Any) -> AgentCandidateSetCommitDocument:
    values: dict[str, Any] = {
        "commit_id": commit_id,
        "session_id": SESSION,
        "project_id": PROJECT,
        "idempotency_key": f"key-{commit_id}",
        "request_hash": "h",
        "chip_id": "chip-1",
        "qid": "0",
        "committed_by": "owner",
        "state_version_before": 0,
        "state_version_after": 1,
    }
    values.update(fields)
    doc = AgentCandidateSetCommitDocument(**values)
    doc.insert()
    return doc


def _raw(commit_id: str) -> dict[str, Any]:
    raw = AgentCandidateCommitDocument.get_collection().find_one({"commit_id": commit_id})
    assert raw is not None
    return raw


def test_reads_stay_in_the_session(init_db: Any) -> None:
    _commit("c-1", status="committed")
    _commit("c-2", session_id="s-2", status="committed")
    _set_commit("cs-1")
    repo = MongoAgentCandidateCommitRepository()

    assert repo.find_commit(PROJECT, SESSION, "c-2") is None
    assert repo.find_commit(PROJECT, SESSION, "c-1") is not None
    assert repo.find_set_commit(PROJECT, SESSION, "cs-1") is not None
    assert repo.find_set_commit("proj-2", SESSION, "cs-1") is None
    assert [c.commit_id for c in repo.list_commits(PROJECT, SESSION)] == ["c-1"]
    assert [c.commit_id for c in repo.list_set_commits(PROJECT, SESSION)] == ["cs-1"]
    by_key = repo.find_by_key(AgentCandidateSetCommitDocument, PROJECT, SESSION, "key-cs-1")
    assert by_key is not None
    assert by_key.commit_id == "cs-1"
    assert repo.count_committed_by_session_id(SESSION) == 1


def test_find_live_matches_only_the_given_statuses(init_db: Any) -> None:
    _commit("c-1", status="failed")
    repo = MongoAgentCandidateCommitRepository()

    assert repo.find_live(PROJECT, SESSION, "a-1", "rabi", statuses=("committed",)) is None
    _commit("c-2", status="committed")
    live = repo.find_live(PROJECT, SESSION, "a-1", "rabi", statuses=("committed",))
    assert live is not None
    assert live.commit_id == "c-2"


def test_status_lists_return_ids_and_matched_status(init_db: Any) -> None:
    _commit("c-1", status="committing")
    _commit("c-2", status="committed", backend_status="queued")
    _set_commit("cs-1", status="reserving")
    repo = MongoAgentCandidateCommitRepository()

    assert repo.list_in_statuses(
        AgentCandidateCommitDocument, PROJECT, SESSION, ("reserving", "committing")
    ) == [CommitStatusRow("c-1", "committing")]
    assert repo.list_in_statuses(
        AgentCandidateSetCommitDocument, PROJECT, SESSION, ("reserving",)
    ) == [CommitStatusRow("cs-1", "reserving")]
    assert repo.list_backend_in_statuses(PROJECT, SESSION, ("queued",)) == [
        CommitStatusRow("c-2", "queued")
    ]


def test_commit_reservation_inserts_once_per_key(init_db: Any) -> None:
    repo = MongoAgentCandidateCommitRepository()

    assert repo.insert_or_existing(_commit("c-1", insert=False, status="reserving")) is None
    existing = repo.insert_or_existing(
        _commit("c-2", insert=False, idempotency_key="key-c-1", status="reserving")
    )

    assert existing is not None
    assert existing.commit_id == "c-1"


def test_a_reserving_commit_is_confirmed_or_deleted_once(init_db: Any) -> None:
    repo = MongoAgentCandidateCommitRepository()
    confirmed = _commit("c-1", status="reserving")
    released = _commit("c-2", status="reserving")

    assert repo.confirm_reserving(confirmed)
    assert not repo.confirm_reserving(confirmed)
    repo.delete_reserving(released)
    repo.delete_reserving(confirmed)

    assert _raw("c-1")["status"] == "committing"
    assert AgentCandidateCommitDocument.get_collection().find_one({"commit_id": "c-2"}) is None


def test_release_abandoned_fails_old_unconfirmed_records(init_db: Any) -> None:
    _commit(
        "c-apply",
        status="committed",
        backend_status="dispatching",
        backend_dispatch_confirmed=False,
        backend_requested_at=BASE,
        backend_dispatch_token="t-1",
    )
    _commit("c-old", status="reserving", created_at=BASE)
    _commit("c-new", status="reserving", created_at=BASE + timedelta(hours=1))
    _set_commit("cs-old", status="reserving", created_at=BASE)
    repo = MongoAgentCandidateCommitRepository()

    repo.release_abandoned(PROJECT, SESSION, before=BASE + timedelta(minutes=30))

    apply = _raw("c-apply")
    assert (apply["backend_status"], apply["backend_dispatch_token"]) == ("failed", None)
    assert _raw("c-old")["status"] == "failed"
    assert _raw("c-new")["status"] == "reserving"
    stored_set = AgentCandidateSetCommitDocument.get_collection().find_one({"commit_id": "cs-old"})
    assert stored_set is not None
    assert stored_set["status"] == "failed"


def test_backend_apply_reservation_lifecycle(init_db: Any) -> None:
    _commit("c-1", status="committed", backend_error="earlier")
    repo = MongoAgentCandidateCommitRepository()
    fields = {
        "backend_status": "dispatching",
        "backend_dispatch_token": "t-1",
        "backend_dispatch_confirmed": False,
        "backend_error": "",
    }

    previous = repo.reserve_backend_apply(
        PROJECT, SESSION, "c-1", from_statuses=["not_started"], fields=fields
    )
    assert previous is not None
    assert previous["backend_error"] == "earlier"
    assert (
        repo.reserve_backend_apply(
            PROJECT, SESSION, "c-1", from_statuses=["not_started"], fields=fields
        )
        is None
    )
    assert not repo.confirm_backend_dispatch("c-1", "t-2")
    assert repo.confirm_backend_dispatch("c-1", "t-1")

    repo.mark_backend_queued(PROJECT, "c-1", "t-1", operation_id="op-1")
    repo.mark_backend_queued(PROJECT, "c-1", "t-1", operation_id="op-2")

    raw = _raw("c-1")
    assert (raw["backend_status"], raw["backend_operation_id"]) == ("queued", "op-1")


def test_an_unconfirmed_apply_is_restored_to_its_previous_state(init_db: Any) -> None:
    _commit("c-1", status="committed")
    repo = MongoAgentCandidateCommitRepository()
    previous = repo.reserve_backend_apply(
        PROJECT,
        SESSION,
        "c-1",
        from_statuses=["not_started"],
        fields={
            "backend_status": "dispatching",
            "backend_dispatch_token": "t-1",
            "backend_dispatch_confirmed": False,
        },
    )
    assert previous is not None

    repo.restore_backend_apply("c-1", "t-1", {"backend_status": previous["backend_status"]})

    raw = _raw("c-1")
    assert (raw["backend_status"], raw["backend_dispatch_token"]) == ("not_started", None)


def test_set_while_dispatching_ignores_a_moved_on_apply(init_db: Any) -> None:
    _commit("c-1", backend_status="queued", backend_dispatch_token="t-1")
    _commit("c-2", backend_status="dispatching", backend_dispatch_token="t-1")
    repo = MongoAgentCandidateCommitRepository()

    repo.set_while_dispatching(PROJECT, "c-1", "t-1", {"backend_error": "x"})
    repo.set_while_dispatching(PROJECT, "c-2", "t-1", {"backend_error": "y"})

    assert _raw("c-1")["backend_error"] == ""
    assert _raw("c-2")["backend_error"] == "y"


def test_unsettled_applies_are_read_oldest_first_and_failed_as_read(init_db: Any) -> None:
    _commit(
        "c-new",
        backend_status="queued",
        backend_dispatch_token="t-new",
        backend_requested_at=BASE + timedelta(minutes=5),
    )
    _commit(
        "c-old",
        backend_status="applying",
        backend_dispatch_token="t-old",
        backend_requested_at=BASE,
    )
    _commit("c-tokenless", backend_status="queued", backend_requested_at=BASE)
    repo = MongoAgentCandidateCommitRepository()

    applies = repo.list_unsettled_applies(statuses=("queued", "applying"), limit=10)

    assert [a.commit_id for a in applies] == ["c-old", "c-new"]
    old = applies[0]
    assert (old.backend_status, old.backend_dispatch_token, old.chip_id) == (
        "applying",
        "t-old",
        "chip-1",
    )
    assert repo.fail_unsettled_apply(old, reason="crashed", at=BASE)
    assert not repo.fail_unsettled_apply(old, reason="crashed", at=BASE)
    raw = _raw("c-old")
    assert (raw["backend_status"], raw["backend_error"]) == ("failed", "crashed")


def test_holds_reservation_checks_token_and_status(init_db: Any) -> None:
    _commit("c-1", backend_status="applying", backend_dispatch_token="t-1")
    repo = MongoAgentCandidateCommitRepository()

    assert repo.holds_reservation(PROJECT, "c-1", "t-1", statuses=("applying",))
    assert not repo.holds_reservation(PROJECT, "c-1", "t-2", statuses=("applying",))
    assert not repo.holds_reservation(PROJECT, "c-1", "t-1", statuses=("queued",))
