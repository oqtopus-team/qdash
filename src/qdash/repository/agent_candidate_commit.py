"""Reads and conditional writes of an agent session's candidate commits and backend applies.

A commit is reserved against the session's execution barrier before anything is persisted: it
is inserted as ``reserving``, then confirmed as ``committing`` once the session gate passed,
and settled as ``committed`` or ``failed``. A backend apply of a committed candidate is
reserved the same way (``backend_status`` ``dispatching`` with an unconfirmed token), and every
later write names that token, so a superseded attempt changes nothing. This module owns those
queries so the session services never touch the persistence models.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias, TypeVar

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.calibration.agent_session import (
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import datetime

# The stored commits this repository returns and accepts. Services name them through these
# aliases so they depend on the repository's contract, not on the persistence models.
CandidateCommitRecord: TypeAlias = AgentCandidateCommitDocument
CandidateSetCommitRecord: TypeAlias = AgentCandidateSetCommitDocument
CommitT = TypeVar("CommitT", AgentCandidateCommitDocument, AgentCandidateSetCommitDocument)


@dataclass(frozen=True)
class CommitStatusRow:
    """One commit's ID and the status a status query matched it in."""

    commit_id: str
    status: str


@dataclass(frozen=True)
class UnsettledApply:
    """The fields of an unsettled backend apply that its reconciliation reads."""

    project_id: str
    commit_id: str
    session_id: object
    chip_id: object
    backend_status: str
    backend_dispatch_token: str
    backend_operation_id: object
    backend_requested_at: datetime | None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> UnsettledApply:
        return cls(
            project_id=str(raw["project_id"]),
            commit_id=str(raw["commit_id"]),
            session_id=raw.get("session_id"),
            chip_id=raw.get("chip_id"),
            backend_status=str(raw["backend_status"]),
            backend_dispatch_token=str(raw["backend_dispatch_token"]),
            backend_operation_id=raw.get("backend_operation_id"),
            backend_requested_at=raw.get("backend_requested_at"),
        )


class MongoAgentCandidateCommitRepository:
    """Find, reserve, settle, and apply the candidate commits of agent sessions."""

    # --- reads ----------------------------------------------------------------------------

    def find_commit(
        self, project_id: str, session_id: str, commit_id: str
    ) -> AgentCandidateCommitDocument | None:
        """The session's single-parameter commit with this ID."""
        return AgentCandidateCommitDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
        ).run()

    def find_set_commit(
        self, project_id: str, session_id: str, commit_id: str
    ) -> AgentCandidateSetCommitDocument | None:
        """The session's candidate-set commit with this ID."""
        return AgentCandidateSetCommitDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
        ).run()

    def find_by_key(
        self, model: type[CommitT], project_id: str, session_id: str, idempotency_key: str
    ) -> CommitT | None:
        """The session's commit of ``model``'s kind recorded under this idempotency key."""
        return model.find_one(
            {"project_id": project_id, "session_id": session_id, "idempotency_key": idempotency_key}
        ).run()

    def find_live(
        self,
        project_id: str,
        session_id: str,
        action_id: str,
        parameter_name: str,
        *,
        statuses: Collection[str],
    ) -> AgentCandidateCommitDocument | None:
        """A commit of the action's ``parameter_name`` in one of ``statuses``."""
        return AgentCandidateCommitDocument.find_one(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_id": action_id,
                "parameter_name": parameter_name,
                "status": {"$in": list(statuses)},
            }
        ).run()

    def list_commits(self, project_id: str, session_id: str) -> list[AgentCandidateCommitDocument]:
        """Every single-parameter commit of the session."""
        return AgentCandidateCommitDocument.find(
            {"project_id": project_id, "session_id": session_id}
        ).run()

    def list_set_commits(
        self, project_id: str, session_id: str
    ) -> list[AgentCandidateSetCommitDocument]:
        """Every candidate-set commit of the session."""
        return AgentCandidateSetCommitDocument.find(
            {"project_id": project_id, "session_id": session_id}
        ).run()

    def count_committed_by_session_id(self, session_id: str) -> int:
        """How many single-parameter commits of the session with this ID were committed."""
        return AgentCandidateCommitDocument.find(
            {"session_id": session_id, "status": "committed"}
        ).count()

    def list_in_statuses(
        self, model: type[CommitT], project_id: str, session_id: str, statuses: Collection[str]
    ) -> list[CommitStatusRow]:
        """The session's commits of ``model``'s kind in one of ``statuses``."""
        return [
            CommitStatusRow(commit_id=raw["commit_id"], status=raw["status"])
            for raw in model.get_collection().find(
                {
                    "project_id": project_id,
                    "session_id": session_id,
                    "status": {"$in": list(statuses)},
                },
                {"commit_id": 1, "status": 1},
            )
        ]

    def list_backend_in_statuses(
        self, project_id: str, session_id: str, statuses: Collection[str]
    ) -> list[CommitStatusRow]:
        """The session's commits whose backend apply is in one of ``statuses``."""
        return [
            CommitStatusRow(commit_id=raw["commit_id"], status=raw["backend_status"])
            for raw in AgentCandidateCommitDocument.get_collection().find(
                {
                    "project_id": project_id,
                    "session_id": session_id,
                    "backend_status": {"$in": list(statuses)},
                },
                {"commit_id": 1, "backend_status": 1},
            )
        ]

    # --- commit reservation ---------------------------------------------------------------

    def insert_or_existing(self, commit: CommitT) -> CommitT | None:
        """Insert a ``reserving`` commit; None when inserted, else the record holding its key.

        Re-raises the duplicate-key error when no record holds the key, so a collision on
        another unique field is not hidden.
        """
        try:
            commit.insert()
        except DuplicateKeyError:
            existing = self.find_by_key(
                type(commit), commit.project_id, commit.session_id, commit.idempotency_key
            )
            if existing is None:
                raise
            return existing
        return None

    def delete_reserving(self, commit: CommitT) -> None:
        """Remove a commit that is still ``reserving``, freeing its key for a retry."""
        type(commit).get_collection().delete_one(
            {"commit_id": commit.commit_id, "status": "reserving"}
        )

    def confirm_reserving(self, commit: CommitT) -> bool:
        """Move a ``reserving`` commit to ``committing``; False when it was released."""
        confirmed = (
            type(commit)
            .get_collection()
            .find_one_and_update(
                {"commit_id": commit.commit_id, "status": "reserving"},
                {"$set": {"status": "committing"}},
                return_document=ReturnDocument.AFTER,
            )
        )
        return confirmed is not None

    def save(self, commit: CommitT) -> None:
        """Store the whole commit record as it is now."""
        commit.save()

    def release_abandoned(self, project_id: str, session_id: str, *, before: datetime) -> None:
        """Fail the session's commits and applies whose request stopped before ``before``.

        Only an unconfirmed apply reservation or a commit still ``reserving`` is changed, so
        a slow request that later tries to confirm it fails instead of running.
        """
        scope = {"project_id": project_id, "session_id": session_id}
        AgentCandidateCommitDocument.get_collection().update_many(
            {
                **scope,
                "backend_status": "dispatching",
                "backend_dispatch_confirmed": False,
                "backend_requested_at": {"$lt": before},
            },
            {
                "$set": {
                    "backend_status": "failed",
                    "backend_error": "The apply request stopped before it was dispatched",
                    "backend_apply_idempotency_key": None,
                    "backend_apply_request_hash": None,
                    "backend_dispatch_token": None,
                    "backend_dispatch_confirmed": None,
                }
            },
        )
        for model in (AgentCandidateCommitDocument, AgentCandidateSetCommitDocument):
            model.get_collection().update_many(
                {**scope, "status": "reserving", "created_at": {"$lt": before}},
                {
                    "$set": {
                        "status": "failed",
                        "reason": "The commit request stopped before it was reserved; "
                        "nothing was persisted",
                    }
                },
            )

    # --- backend apply reservation --------------------------------------------------------

    def reserve_backend_apply(
        self,
        project_id: str,
        session_id: str,
        commit_id: str,
        *,
        from_statuses: Collection[str],
        fields: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Reserve a committed candidate's apply from one of ``from_statuses``.

        Sets ``fields`` and returns the commit as it was before (raw), or None when the
        commit is not committed or its apply is in another state.
        """
        previous: dict[str, Any] | None = (
            AgentCandidateCommitDocument.get_collection().find_one_and_update(
                {
                    "project_id": project_id,
                    "session_id": session_id,
                    "commit_id": commit_id,
                    "status": "committed",
                    "backend_status": {"$in": list(from_statuses)},
                },
                {"$set": dict(fields)},
                return_document=ReturnDocument.BEFORE,
            )
        )
        return previous

    def restore_backend_apply(
        self, commit_id: str, token: str, restored: Mapping[str, Any]
    ) -> None:
        """Return an unconfirmed reservation to ``restored``, the apply state it replaced."""
        AgentCandidateCommitDocument.get_collection().update_one(
            {
                "commit_id": commit_id,
                "backend_dispatch_token": token,
                "backend_dispatch_confirmed": False,
            },
            {
                "$set": dict(restored)
                | {"backend_dispatch_token": None, "backend_dispatch_confirmed": None}
            },
        )

    def confirm_backend_dispatch(self, commit_id: str, token: str) -> bool:
        """Confirm an apply reservation that is still unconfirmed; False when it was released."""
        confirmed = AgentCandidateCommitDocument.get_collection().find_one_and_update(
            {
                "commit_id": commit_id,
                "backend_dispatch_token": token,
                "backend_status": "dispatching",
                "backend_dispatch_confirmed": False,
            },
            {"$set": {"backend_dispatch_confirmed": True}},
            return_document=ReturnDocument.AFTER,
        )
        return confirmed is not None

    def mark_backend_queued(
        self, project_id: str, commit_id: str, token: str, *, operation_id: str
    ) -> None:
        """Record the dispatched run and move a ``dispatching`` apply to ``queued``.

        The worker records its own run when it starts; that record is never overwritten, and
        an apply the worker already moved on stays where it is.
        """
        collection = AgentCandidateCommitDocument.get_collection()
        reservation = {"commit_id": commit_id, "backend_dispatch_token": token}
        collection.update_one(
            {**reservation, "project_id": project_id, "backend_operation_id": None},
            {"$set": {"backend_operation_id": operation_id}},
        )
        collection.update_one(
            {**reservation, "project_id": project_id, "backend_status": "dispatching"},
            {"$set": {"backend_status": "queued"}},
        )

    def set_while_dispatching(
        self, project_id: str, commit_id: str, token: str, fields: Mapping[str, Any]
    ) -> None:
        """Set ``fields`` only while attempt ``token`` is still ``dispatching``."""
        AgentCandidateCommitDocument.get_collection().update_one(
            {
                "project_id": project_id,
                "commit_id": commit_id,
                "backend_dispatch_token": token,
                "backend_status": "dispatching",
            },
            {"$set": dict(fields)},
        )

    # --- reconciliation -------------------------------------------------------------------

    def list_unsettled_applies(
        self, *, statuses: Collection[str], limit: int
    ) -> list[UnsettledApply]:
        """Applies in ``statuses`` that hold a dispatch token, oldest request first."""
        cursor = (
            AgentCandidateCommitDocument.get_collection()
            .find(
                {
                    "backend_status": {"$in": list(statuses)},
                    "backend_dispatch_token": {"$nin": [None, ""]},
                }
            )
            .sort("backend_requested_at", 1)
            .limit(limit)
        )
        return [UnsettledApply.from_raw(raw) for raw in cursor]

    def fail_unsettled_apply(self, apply: UnsettledApply, *, reason: str, at: datetime) -> bool:
        """Fail an apply while it is still as read; whether this call failed it."""
        result = AgentCandidateCommitDocument.get_collection().update_one(
            {
                "project_id": apply.project_id,
                "commit_id": apply.commit_id,
                "backend_dispatch_token": apply.backend_dispatch_token,
                "backend_status": apply.backend_status,
            },
            {
                "$set": {
                    "backend_status": "failed",
                    "backend_verified": False,
                    "backend_error": reason,
                    "backend_applied_at": at,
                }
            },
        )
        return int(result.modified_count) == 1

    def holds_reservation(
        self,
        project_id: object,
        commit_id: object,
        token: object,
        *,
        statuses: Collection[str],
    ) -> bool:
        """Whether the commit's apply with ``token`` is in one of ``statuses``."""
        holding = AgentCandidateCommitDocument.get_collection().find_one(
            {
                "project_id": project_id,
                "commit_id": commit_id,
                "backend_dispatch_token": token,
                "backend_status": {"$in": list(statuses)},
            },
            {"commit_id": 1},
        )
        return holding is not None


__all__ = [
    "CandidateCommitRecord",
    "CandidateSetCommitRecord",
    "CommitStatusRow",
    "MongoAgentCandidateCommitRepository",
    "UnsettledApply",
]
