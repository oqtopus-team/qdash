"""Repository for the per-user Agent chat sessions the API services read and write.

The chat message, steer, turn and branch models are the embedded shapes a session stores;
services build and read them through this module so they depend on the repository's
contract, not on the persistence model.

A session is *visible* unless it is a branch the runtime has not forked yet or a deleted
chat; it is *live* unless deleted (a pending branch included); a deleted chat kept until
its store is removed is a *tombstone*. Every write that must not race a delete is one
conditional update on the session's document ID and these states, never a whole-document
save, so a write racing a delete cannot bring the chat back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.agent_chat_session import (
    AgentChatBranchOrigin,
    AgentChatMessage,
    AgentChatServerTurn,
    AgentChatSessionDocument,
    AgentChatSteer,
    TurnStatus,
)
from qdash.dbmodel.workspace.agent_chat_turn import AgentChatTurnDocument

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from datetime import datetime

# The stored chat session this repository returns.
AgentChatSessionRecord: TypeAlias = AgentChatSessionDocument

_VISIBLE: Final[Mapping[str, Any]] = {"branch.status": {"$ne": "pending"}, "deleted_at": None}
_LIVE: Final[Mapping[str, Any]] = {"deleted_at": None}
_TOMBSTONE: Final[Mapping[str, Any]] = {"deleted_at": {"$ne": None}}


def _at_revision(revision: int) -> dict[str, Any]:
    """Match a document still at ``revision`` (a missing field is revision 0)."""
    return {"revision": revision} if revision else {"revision": {"$in": [0, None]}}


def _store_users(username: str, store: str) -> dict[str, Any]:
    """Every session of ``username`` that uses ``store``, pending branches included."""
    return {
        "username": username,
        "$or": [
            {"store_session_id": store},
            {"session_id": store, "store_session_id": None},
        ],
    }


def _lease_over(at: datetime) -> dict[str, Any]:
    return {
        "$or": [
            {"branch.lease_expires_at": None},
            {"branch.lease_expires_at": {"$lte": at}},
        ]
    }


class MongoAgentChatSessionRepository:
    """Find, create and conditionally update a user's chat sessions."""

    # --- reads ---------------------------------------------------------------------------

    def find(self, username: str, session_id: str) -> AgentChatSessionDocument | None:
        """The user's chat session with this ID in any state, or None."""
        return AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id}
        ).run()

    def find_by_id(self, record: AgentChatSessionRecord) -> AgentChatSessionDocument | None:
        """The stored copy of ``record``, read again by its document ID."""
        return AgentChatSessionDocument.find_one({"_id": record.id}).run()

    def find_session(
        self, username: str, session_id: str, *, pending: bool = False
    ) -> AgentChatSessionDocument | None:
        """A session that is not deleted; a pending branch only with ``pending``."""
        return AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id},
            _LIVE if pending else _VISIBLE,
        ).run()

    def is_visible(self, record: AgentChatSessionRecord) -> bool:
        """Whether ``record``'s document, by its ID, is still visible."""
        return AgentChatSessionDocument.find_one({"_id": record.id, **_VISIBLE}).run() is not None

    def find_tombstone(self, username: str, session_id: str) -> AgentChatSessionDocument | None:
        """The user's deleted chat with this ID, kept until its store is removed."""
        return AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id, **_TOMBSTONE}
        ).run()

    def list_visible(self, username: str) -> list[AgentChatSessionDocument]:
        """The user's visible sessions, most recently updated first."""
        return (
            AgentChatSessionDocument.find({"username": username}, _VISIBLE)
            .sort("-updated_at")
            .to_list()
        )

    def store_used(self, username: str, store: str) -> bool:
        """Whether a session of the user, pending or a tombstone included, uses ``store``."""
        return AgentChatSessionDocument.find_one(_store_users(username, store)).run() is not None

    def store_live(self, username: str, store: str) -> bool:
        """Whether a session that is not deleted, a pending branch included, uses ``store``."""
        query = {**_store_users(username, store), **_LIVE}
        return AgentChatSessionDocument.find_one(query).run() is not None

    def store_named_by_branch(self, username: str, store: str) -> bool:
        """Whether a session of the user names ``store`` as the store it uses."""
        return (
            AgentChatSessionDocument.find_one(
                {"username": username, "store_session_id": store}
            ).run()
            is not None
        )

    def list_store_tombstones(self, username: str, store: str) -> list[AgentChatSessionDocument]:
        """The deleted chats kept for ``store``."""
        return AgentChatSessionDocument.find(
            {**_store_users(username, store), **_TOMBSTONE}
        ).to_list()

    def has_store_tombstone(self, username: str, store: str) -> bool:
        """Whether a deleted chat is kept for ``store``."""
        query = {**_store_users(username, store), **_TOMBSTONE}
        return AgentChatSessionDocument.find_one(query).run() is not None

    def list_expired_pending_branches(
        self, username: str, *, at: datetime, limit: int
    ) -> list[AgentChatSessionDocument]:
        """At most ``limit`` live pending branches whose request lease is over at ``at``."""
        query = {"username": username, "branch.status": "pending", **_LIVE, **_lease_over(at)}
        return AgentChatSessionDocument.find(query).limit(limit).to_list()

    def list_tombstones(
        self, username: str, *, limit: int, stop_pending: bool = False
    ) -> list[AgentChatSessionDocument]:
        """At most ``limit`` deleted chats; only unconfirmed stops with ``stop_pending``."""
        query: dict[str, Any] = {"username": username, **_TOMBSTONE}
        if stop_pending:
            query["stop_pending"] = True
        return AgentChatSessionDocument.find(query).limit(limit).to_list()

    def turn_projects(
        self,
        username: str,
        request_ids: Sequence[str],
        *,
        session_ids: Sequence[str] | None = None,
    ) -> set[str]:
        """The projects the user's recorded turns with these request IDs were admitted in.

        With ``session_ids`` only turns of those sessions count; otherwise every chat of
        the user is searched.
        """
        query: dict[str, Any] = {"username": username, "request_id": {"$in": list(request_ids)}}
        if session_ids is not None:
            query["session_id"] = {"$in": list(session_ids)}
        return {turn.project_id for turn in AgentChatTurnDocument.find(query).to_list()}

    # --- creates -------------------------------------------------------------------------

    def insert(self, record: AgentChatSessionRecord) -> bool:
        """Store a new session; False when one with its owner and ID was stored first."""
        try:
            record.insert()
        except DuplicateKeyError:
            return False
        return True

    def insert_if_absent(self, *, username: str, session_id: str, title: str) -> bool:
        """Create an empty chat session; False when one with this ID was stored first."""
        return self.insert(
            AgentChatSessionDocument(username=username, session_id=session_id, title=title)
        )

    # --- conditional updates -------------------------------------------------------------

    def update_visible(
        self,
        record: AgentChatSessionRecord,
        changes: Mapping[str, Any],
        *,
        revision: int | None = None,
        running_turn: str | None = None,
    ) -> bool:
        """Set ``changes`` on the session while it is visible; whether it matched.

        With ``revision`` the write applies only while the session is still at that
        revision, and bumps it. With ``running_turn`` it applies only while that turn
        is the session's recorded turn and still runs.
        """
        query: dict[str, Any] = {"_id": record.id, **_VISIBLE}
        update: dict[str, Any] = {"$set": dict(changes)}
        if revision is not None:
            query.update(_at_revision(revision))
            update["$inc"] = {"revision": 1}
        if running_turn is not None:
            query.update({"turn.request_id": running_turn, "turn.status": "running"})
        return bool(
            AgentChatSessionDocument.get_collection().update_one(query, update).matched_count
        )

    def request_turn_stop(
        self, username: str, session_id: str, turn_request_id: str | None
    ) -> None:
        """Mark the visible session's running turn (only ``turn_request_id``, if given) stopped."""
        query: dict[str, Any] = {
            "username": username,
            "session_id": session_id,
            **_VISIBLE,
            "turn.status": "running",
        }
        if turn_request_id is not None:
            query["turn.request_id"] = turn_request_id
        AgentChatSessionDocument.get_collection().update_one(
            query, {"$set": {"turn.stop_requested": True}}
        )

    def tombstone(self, record: AgentChatSessionRecord) -> bool:
        """Mark the live session deleted; whether it was live."""
        result = AgentChatSessionDocument.get_collection().update_one(
            {"_id": record.id, **_LIVE}, {"$set": {"deleted_at": now()}}
        )
        return bool(result.matched_count)

    def set_stop_pending(self, record: AgentChatSessionRecord, *, pending: bool) -> None:
        """Record on a deleted chat whether its turn is still to be confirmed stopped."""
        AgentChatSessionDocument.get_collection().update_one(
            {"_id": record.id, **_TOMBSTONE}, {"$set": {"stop_pending": pending}}
        )

    def delete_store_tombstones(
        self, username: str, store: str, records: Collection[AgentChatSessionRecord]
    ) -> None:
        """Delete these records of the deleted chats kept for ``store``, and no others."""
        AgentChatSessionDocument.get_collection().delete_many(
            {
                **_store_users(username, store),
                **_TOMBSTONE,
                "_id": {"$in": [record.id for record in records]},
            }
        )

    # --- pending branches ----------------------------------------------------------------

    def claim_pending_branch(
        self,
        record: AgentChatSessionRecord,
        operation_id: str,
        *,
        at: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        """Hand a live pending branch whose lease is over at ``at`` to ``operation_id``."""
        result = AgentChatSessionDocument.get_collection().update_one(
            {"_id": record.id, "branch.status": "pending", **_LIVE, **_lease_over(at)},
            {
                "$set": {
                    "branch.operation_id": operation_id,
                    "branch.lease_expires_at": lease_expires_at,
                }
            },
        )
        return bool(result.matched_count)

    def release_branch_lease(self, record: AgentChatSessionRecord, operation_id: str) -> None:
        """End the lease ``operation_id`` holds on the pending branch."""
        AgentChatSessionDocument.get_collection().update_one(
            {"_id": record.id, "branch.status": "pending", "branch.operation_id": operation_id},
            {"$set": {"branch.lease_expires_at": None}},
        )

    def finish_pending_branch(
        self, record: AgentChatSessionRecord, operation_id: str, *, conversation_id: str
    ) -> bool:
        """Make the live pending branch ready while ``operation_id`` holds it."""
        result = AgentChatSessionDocument.get_collection().update_one(
            {
                "_id": record.id,
                "branch.status": "pending",
                "branch.operation_id": operation_id,
                **_LIVE,
            },
            {
                "$set": {
                    "conversation_id": conversation_id,
                    "branch.status": "ready",
                    "branch.operation_id": None,
                    "branch.lease_expires_at": None,
                    "updated_at": now(),
                }
            },
        )
        return bool(result.matched_count)

    def tombstone_pending_branch(self, record: AgentChatSessionRecord, operation_id: str) -> bool:
        """Mark the live pending branch ``operation_id`` holds deleted; whether it did."""
        result = AgentChatSessionDocument.get_collection().update_one(
            {
                "_id": record.id,
                "branch.status": "pending",
                "branch.operation_id": operation_id,
                **_LIVE,
            },
            {"$set": {"deleted_at": now()}},
        )
        return bool(result.matched_count)


__all__ = [
    "AgentChatBranchOrigin",
    "AgentChatMessage",
    "AgentChatServerTurn",
    "AgentChatSessionRecord",
    "AgentChatSteer",
    "MongoAgentChatSessionRepository",
    "TurnStatus",
]
