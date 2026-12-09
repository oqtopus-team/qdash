"""Reads of agent sessions and their actions, and the conditional session state updates.

A list row of an agent session shows the session, its actions, and how many of its
interventions are unanswered and decisions are recorded. Each batched read here covers every
session of one page in one query, so a page never reads per session.

A session's state changes only through conditional updates: each names the state the caller
decided on (``expect``), so a request that lost a race changes nothing. ``advance_state`` also
increments ``state_version``. The Slack start and end messages of a session are leased the
same way, one attempt at a time.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_session import AgentNotificationStatus
from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from datetime import datetime

# The stored records this repository returns. Services name them through these aliases so
# they depend on the repository's contract, not on the persistence models.
AgentSessionRecord: TypeAlias = AgentSessionDocument
AgentActionRecord: TypeAlias = AgentActionDocument
AgentDecisionRecord: TypeAlias = AgentDecisionDocument

# The two Slack lifecycle messages a session stores, each in its own field.
NotificationSlot = Literal["start_notification", "end_notification"]


class DuplicateRecordError(RuntimeError):
    """A record written from a session's pending payload collides with another record.

    Raised from the duplicate-key error a unique index reported (another record already
    holds the idempotency key); nothing was written.
    """


class MongoAgentSessionRepository:
    """Read, record, and conditionally update agent sessions and read their decisions."""

    # --- one session ----------------------------------------------------------------------

    def find(self, project_id: str, session_id: str) -> AgentSessionDocument | None:
        """The project's agent session with this ID."""
        return AgentSessionDocument.find_one(
            {"project_id": project_id, "session_id": session_id}
        ).run()

    def find_in_any_project(self, session_id: str) -> AgentSessionDocument | None:
        """The agent session with this ID, in any project; session IDs are unique."""
        return AgentSessionDocument.find_one({"session_id": session_id}).run()

    def insert(
        self, doc: AgentSessionDocument, *, on_duplicate: Callable[[], None] | None = None
    ) -> None:
        """Insert a new session.

        When a unique index refuses it, ``on_duplicate`` runs (nothing was written) and the
        duplicate-key error is raised again.
        """
        try:
            doc.insert()
        except DuplicateKeyError:
            if on_duplicate is not None:
                on_duplicate()
            raise

    def set_fields(
        self,
        project_id: str,
        session_id: str,
        fields: Mapping[str, Any],
        *,
        expect: Mapping[str, Any] | None = None,
    ) -> bool:
        """Set ``fields`` while the session matches ``expect``; whether it changed."""
        result = AgentSessionDocument.get_collection().update_one(
            {"project_id": project_id, "session_id": session_id, **(expect or {})},
            {"$set": dict(fields)},
        )
        return int(result.modified_count) == 1

    def pass_gate(
        self, project_id: str, session_id: str, *, expect: Mapping[str, Any], at: datetime
    ) -> bool:
        """Stamp ``execution_gate_at`` while the session matches ``expect``; whether it did.

        One atomic update, so an operation that passes is ordered before any later pause.
        """
        passed = AgentSessionDocument.get_collection().find_one_and_update(
            {"project_id": project_id, "session_id": session_id, **expect},
            {"$set": {"execution_gate_at": at}},
            return_document=ReturnDocument.AFTER,
        )
        return passed is not None

    # --- lists ----------------------------------------------------------------------------

    def list_newest(
        self,
        project_id: str,
        *,
        chip_id: str | None,
        created_by: str | None,
        statuses: Collection[str] | None,
        limit: int,
    ) -> list[AgentSessionDocument]:
        """The project's sessions, newest first, filtered by each criterion that is given."""
        query: dict[str, Any] = {"project_id": project_id}
        if chip_id is not None and chip_id != "":
            query["chip_id"] = chip_id
        if created_by is not None and created_by != "":
            query["created_by"] = created_by
        if statuses is not None and len(statuses) > 0:
            query["status"] = {"$in": sorted(statuses)}
        return (
            AgentSessionDocument.find(query)
            .sort([("created_at", SortDirection.DESCENDING)])
            .limit(limit)
            .run()
        )

    def list_covering(
        self, project_id: str, chip_id: str, created_by: str, qids: Sequence[str], *, status: str
    ) -> list[AgentSessionDocument]:
        """The user's sessions on the chip in ``status`` whose policy targets one of ``qids``."""
        return AgentSessionDocument.find(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "created_by": created_by,
                "status": status,
                "policy.qids": {"$in": list(qids)},
            }
        ).run()

    def list_overdue(
        self, *, statuses: Collection[str], at: datetime, limit: int
    ) -> list[AgentSessionDocument]:
        """Sessions in ``statuses`` whose expiry passed at ``at`` and that hold a start message."""
        return AgentSessionDocument.find(
            {
                "status": {"$in": list(statuses)},
                "expires_at": {"$lte": at},
                "start_notification": {"$ne": None},
            },
            limit=limit,
        ).run()

    def list_decisions(self, project_id: str, session_id: str) -> list[AgentDecisionDocument]:
        """The session's recorded decisions, oldest first."""
        return AgentDecisionDocument.find(
            {"project_id": project_id, "session_id": session_id},
            sort=[("recorded_at", SortDirection.ASCENDING)],
        ).run()

    # --- Slack lifecycle messages ---------------------------------------------------------

    def disable_notification(self, session_id: str, slot: NotificationSlot) -> None:
        """Mark a pending or failed message disabled: Slack is not configured."""
        AgentSessionDocument.get_collection().update_one(
            {"session_id": session_id, f"{slot}.status": {"$in": ["pending", "failed"]}},
            {"$set": {f"{slot}.status": AgentNotificationStatus.DISABLED.value}},
        )

    def lease_notification(
        self, session_id: str, slot: NotificationSlot, *, at: datetime, lease_until: datetime
    ) -> bool:
        """Take a due message for one attempt; whether this attempt holds it."""
        leased = AgentSessionDocument.get_collection().find_one_and_update(
            {"session_id": session_id, **_notification_due(slot, at)},
            {
                "$set": {
                    f"{slot}.status": AgentNotificationStatus.SENDING.value,
                    f"{slot}.lease_until": lease_until,
                    f"{slot}.last_attempt_at": at,
                },
                "$inc": {f"{slot}.attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        return leased is not None

    def finish_notification(
        self, session_id: str, slot: NotificationSlot, fields: Mapping[str, Any]
    ) -> None:
        """Record an attempt's outcome and release its lease.

        ``fields`` are named as in the slot (``status``, not the path).
        """
        AgentSessionDocument.get_collection().update_one(
            {"session_id": session_id},
            {
                "$set": {
                    **{f"{slot}.{name}": value for name, value in fields.items()},
                    f"{slot}.lease_until": None,
                }
            },
        )

    def list_due_notifications(
        self, slot: NotificationSlot, *, at: datetime, limit: int
    ) -> list[AgentSessionDocument]:
        """Sessions whose message in ``slot`` is due at ``at``: pending and due, or lease expired."""
        return AgentSessionDocument.find(_notification_due(slot, at), limit=limit).run()

    # --- the sessions of a page -----------------------------------------------------------

    def list_sessions(
        self, project_id: str, session_ids: Sequence[str]
    ) -> list[AgentSessionDocument]:
        """The project's agent sessions with these IDs."""
        return AgentSessionDocument.find(_scope(project_id, session_ids)).run()

    def list_actions(
        self, project_id: str, session_ids: Sequence[str]
    ) -> list[AgentActionDocument]:
        """The recorded actions of the project's agent sessions with these IDs."""
        return AgentActionDocument.find(_scope(project_id, session_ids)).run()

    def count_interventions(
        self, project_id: str, session_ids: Sequence[str], *, statuses: Collection[str]
    ) -> Counter[str]:
        """How many interventions in one of ``statuses`` each session has, by session ID."""
        counts: Counter[str] = Counter()
        for doc in AgentInterventionDocument.get_collection().find(
            {**_scope(project_id, session_ids), "status": {"$in": sorted(statuses)}},
            {"_id": 0, "session_id": 1},
        ):
            counts[str(doc["session_id"])] += 1
        return counts

    def count_decisions(self, project_id: str, session_ids: Sequence[str]) -> Counter[str]:
        """How many decisions each session recorded, by session ID."""
        counts: Counter[str] = Counter()
        for doc in AgentDecisionDocument.get_collection().find(
            _scope(project_id, session_ids), {"_id": 0, "session_id": 1}
        ):
            counts[str(doc["session_id"])] += 1
        return counts

    def policy_qids(self, project_id: str, session_ids: Sequence[str]) -> dict[str, list[str]]:
        """The qubits each session's policy targets, by session ID; only that field is read."""
        return {
            str(doc["session_id"]): [str(q) for q in (doc.get("policy") or {}).get("qids") or []]
            for doc in AgentSessionDocument.get_collection().find(
                _scope(project_id, session_ids), {"_id": 0, "session_id": 1, "policy.qids": 1}
            )
        }

    def advance_state(
        self,
        project_id: str,
        session_id: str,
        *,
        expect: Mapping[str, Any],
        fields: Mapping[str, Any],
        increments: Mapping[str, int] | None = None,
    ) -> bool:
        """Set ``fields`` and increment ``state_version`` while the session matches ``expect``.

        ``increments`` replaces the default ``{"state_version": 1}``, for an update that also
        counts something else. One atomic update: False when another update changed the
        session first.
        """
        updated = AgentSessionDocument.get_collection().find_one_and_update(
            {"project_id": project_id, "session_id": session_id, **expect},
            {"$set": dict(fields), "$inc": dict(increments or {"state_version": 1})},
            return_document=ReturnDocument.AFTER,
        )
        return updated is not None

    def list_with_pending_intervention(self, *, limit: int) -> list[AgentSessionDocument]:
        """Sessions whose pause still carries an intervention record to write, in any project."""
        return AgentSessionDocument.find({"pending_intervention": {"$ne": None}}, limit=limit).run()

    def list_actions_by_ids(
        self, project_id: str, session_id: str, action_ids: Collection[str]
    ) -> list[AgentActionDocument]:
        """The session's recorded actions with these IDs."""
        return AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_id": {"$in": sorted(action_ids)},
            }
        ).run()

    def list_actions_of_type(
        self, project_id: str, session_id: str, action_type: str
    ) -> list[AgentActionDocument]:
        """The session's recorded actions of ``action_type``."""
        return AgentActionDocument.find(
            {"project_id": project_id, "session_id": session_id, "action_type": action_type}
        ).run()


def _scope(project_id: str, session_ids: Sequence[str]) -> dict[str, object]:
    return {"project_id": project_id, "session_id": {"$in": list(session_ids)}}


def _notification_due(slot: NotificationSlot, at: datetime) -> dict[str, Any]:
    """A pending message whose next attempt is due, or an attempt whose lease ran out."""
    return {
        "$or": [
            {
                f"{slot}.status": "pending",
                "$or": [
                    {f"{slot}.next_attempt_at": None},
                    {f"{slot}.next_attempt_at": {"$lte": at}},
                ],
            },
            {f"{slot}.status": "sending", f"{slot}.lease_until": {"$lt": at}},
        ]
    }


__all__ = [
    "AgentActionRecord",
    "AgentDecisionRecord",
    "AgentSessionRecord",
    "DuplicateRecordError",
    "MongoAgentSessionRepository",
    "NotificationSlot",
]
