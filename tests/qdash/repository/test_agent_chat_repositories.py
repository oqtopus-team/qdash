"""Tests for the chat session, store and share repositories' scoped and conditional writes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument
from qdash.repository.agent_chat_session import (
    AgentChatBranchOrigin,
    AgentChatMessage,
    AgentChatSessionRecord,
    MongoAgentChatSessionRepository,
)
from qdash.repository.agent_chat_share import AgentChatShareRecord, MongoAgentChatShareRepository
from qdash.repository.agent_chat_store import MongoAgentChatStoreRepository


def _session(session_id: str, **fields: Any) -> AgentChatSessionRecord:
    repo = MongoAgentChatSessionRepository()
    doc = AgentChatSessionRecord(username="alice", session_id=session_id, **fields)
    assert repo.insert(doc)
    return doc


def _pending_branch(session_id: str, **branch: Any) -> AgentChatSessionRecord:
    origin = AgentChatBranchOrigin(
        source_session_id="root", source_entry_id="e1", status="pending", **branch
    )
    return _session(session_id, store_session_id="root", branch=origin)


def test_lookups_hide_pending_branches_and_tombstones(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    root = _session("root")
    pending = _pending_branch("b1")
    assert repo.tombstone(root)

    assert repo.find_session("alice", "root") is None
    assert repo.find_session("alice", "b1") is None
    found = repo.find_session("alice", "b1", pending=True)
    assert found is not None and found.session_id == "b1"
    assert repo.find("alice", "root") is not None
    assert repo.find_tombstone("alice", "root") is not None
    assert not repo.is_visible(pending)
    assert repo.list_visible("alice") == []
    assert repo.store_used("alice", "root")
    assert repo.store_live("alice", "root")
    assert repo.store_named_by_branch("alice", "root")
    assert not repo.store_used("bob", "root")
    assert not repo.insert(AgentChatSessionRecord(username="alice", session_id="root"))


def test_update_visible_applies_only_at_the_read_revision(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    doc = _session("s1")
    messages = [AgentChatMessage(role="user", content="hi").model_dump()]

    assert repo.update_visible(doc, {"messages": messages}, revision=doc.revision)
    assert not repo.update_visible(doc, {"title": "stale"}, revision=doc.revision)
    stored = repo.find_by_id(doc)
    assert stored is not None
    assert stored.revision == 1
    assert [m.content for m in stored.messages] == ["hi"]
    assert stored.title == "New Chat"

    assert repo.tombstone(doc)
    assert not repo.update_visible(doc, {"title": "after delete"})


def test_pending_branch_is_claimed_only_after_its_lease(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    at = now()
    branch = _pending_branch("b1", operation_id="first", lease_expires_at=at + timedelta(minutes=1))

    assert not repo.claim_pending_branch(branch, "second", at=at, lease_expires_at=at)
    assert repo.list_expired_pending_branches("alice", at=at, limit=10) == []
    repo.release_branch_lease(branch, "first")
    assert [d.session_id for d in repo.list_expired_pending_branches("alice", at=at, limit=10)] == [
        "b1"
    ]
    assert repo.claim_pending_branch(
        branch, "second", at=at, lease_expires_at=at + timedelta(minutes=1)
    )

    assert not repo.finish_pending_branch(branch, "first", conversation_id="c1")
    assert repo.finish_pending_branch(branch, "second", conversation_id="c1")
    ready = repo.find_session("alice", "b1")
    assert ready is not None and ready.branch is not None
    assert (ready.conversation_id, ready.branch.status) == ("c1", "ready")
    assert not repo.tombstone_pending_branch(branch, "second")


def test_store_tombstones_are_listed_and_deleted_by_what_was_read(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    root = _session("root")
    branch = _session("b1", store_session_id="root")
    _session("other")
    for doc in (root, branch):
        assert repo.tombstone(doc)
    repo.set_stop_pending(branch, pending=True)

    assert {d.session_id for d in repo.list_store_tombstones("alice", "root")} == {"root", "b1"}
    assert [d.session_id for d in repo.list_tombstones("alice", limit=10, stop_pending=True)] == [
        "b1"
    ]
    assert len(repo.list_tombstones("alice", limit=1)) == 1
    assert not repo.store_live("alice", "root")

    repo.delete_store_tombstones("alice", "root", [root])
    assert repo.has_store_tombstone("alice", "root")
    repo.delete_store_tombstones("alice", "root", [branch])
    assert not repo.has_store_tombstone("alice", "root")
    assert repo.find("alice", "other") is not None


def test_turn_projects_are_scoped_to_the_sessions_when_given(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    for session_id, project_id in (("s1", "p1"), ("s2", "p2")):
        AgentChatTurnDocument(
            username="alice",
            session_id=session_id,
            request_id="r1",
            project_id=project_id,
            planner_model="openai/gpt",
        ).insert()

    assert repo.turn_projects("alice", ["r1"], session_ids=["s1"]) == {"p1"}
    assert repo.turn_projects("alice", ["r1"]) == {"p1", "p2"}
    assert repo.turn_projects("bob", ["r1"]) == set()


def test_request_turn_stop_marks_only_the_named_running_turn(init_db: Any) -> None:
    repo = MongoAgentChatSessionRepository()
    doc = _session("s1")
    turn = {"request_id": "r1", "status": "running", "start_index": 0}
    assert repo.update_visible(doc, {"turn": turn})

    repo.request_turn_stop("alice", "s1", "r2")
    stored = repo.find_by_id(doc)
    assert stored is not None and stored.turn is not None
    assert not stored.turn.stop_requested
    repo.request_turn_stop("alice", "s1", None)
    stored = repo.find_by_id(doc)
    assert stored is not None and stored.turn is not None
    assert stored.turn.stop_requested


def test_teardown_is_held_by_one_operation_until_released(init_db: Any) -> None:
    repo = MongoAgentChatStoreRepository()

    assert repo.acquire_teardown("alice", "s1", "op-1", lease=timedelta(minutes=5))
    assert not repo.acquire_teardown("alice", "s1", "op-2", lease=timedelta(minutes=5))
    assert repo.teardown_held("alice", "s1")
    assert not repo.teardown_held("bob", "s1")
    assert repo.holds_teardown("alice", "s1", "op-1")
    assert not repo.holds_teardown("alice", "s1", "op-2")

    repo.release_teardown("alice", "s1", "op-2")
    assert repo.teardown_held("alice", "s1")
    repo.release_teardown("alice", "s1", "op-1")
    assert not repo.teardown_held("alice", "s1")
    assert repo.acquire_teardown("alice", "s1", "op-2", lease=timedelta(minutes=5))


def test_store_generation_is_stable_until_forgotten(init_db: Any) -> None:
    repo = MongoAgentChatStoreRepository()

    first = repo.store_generation("alice", "s1")
    assert repo.store_generation("alice", "s1") == first
    assert repo.store_generation("bob", "s1") != first
    repo.forget_generation("alice", "s1", "not-current")
    assert repo.store_generation("alice", "s1") == first
    repo.forget_generation("alice", "s1", first)
    assert repo.store_generation("alice", "s1") != first


def test_share_is_unique_per_project_owner_and_chat(init_db: Any) -> None:
    repo = MongoAgentChatShareRepository()

    def share(project_id: str) -> AgentChatShareRecord:
        return AgentChatShareRecord(
            project_id=project_id, owner_username="alice", source_session_id="s1"
        )

    first = share("p1")
    assert repo.insert(first)
    assert not repo.insert(share("p1"))
    assert repo.insert(share("p2"))

    repo.update_for_chat("p1", "alice", "s1", {"title": "Updated"})
    stored = repo.find_for_chat("p1", "alice", "s1")
    assert stored is not None and stored.title == "Updated"
    assert repo.find(first.share_id, project_id="p2") is None

    repo.delete(first.share_id, project_id="p2")
    assert repo.find(first.share_id, project_id="p1") is not None
    repo.delete(first.share_id, project_id="p1")
    assert repo.find_for_chat("p1", "alice", "s1") is None
    repo.delete_for_chat("alice", "s1")
    assert repo.find_for_chat("p2", "alice", "s1") is None
