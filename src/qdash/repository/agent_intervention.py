"""Reads and conditional writes of agent interventions.

An intervention's state is decided by conditional updates: each write names the state it
expects (a status, a response ID, a lease's attempt number), so a request that lost a race
changes nothing. The Slack delivery (``notification``) and the Forum thread
(``forum_thread``) of an intervention are leased the same way, one attempt at a time. This
module owns those queries so the intervention services never touch the persistence model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeAlias

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentForumThreadStatus,
    AgentInterventionStatus,
    AgentNotificationStatus,
)
from qdash.dbmodel.agent_session import AgentInterventionDocument
from qdash.dbmodel.odm import SortDirection
from qdash.repository.agent_session import DuplicateRecordError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import datetime

# The stored intervention this repository returns and accepts. Services name it through this
# alias so they depend on the repository's contract, not on the persistence model.
AgentInterventionRecord: TypeAlias = AgentInterventionDocument


class MongoAgentInterventionRepository:
    """Find, record, and conditionally update agent interventions."""

    # --- reads ----------------------------------------------------------------------------

    def find(self, intervention_id: str) -> AgentInterventionDocument | None:
        """The intervention with this ID, in any project."""
        return AgentInterventionDocument.find_one({"intervention_id": intervention_id}).run()

    def find_in_session(
        self,
        project_id: str,
        session_id: str,
        intervention_id: str,
        *,
        previous_intervention_id: str | None = None,
    ) -> AgentInterventionDocument | None:
        """The session's intervention with this ID; one that continues ``previous`` if given."""
        query: dict[str, Any] = {
            "project_id": project_id,
            "session_id": session_id,
            "intervention_id": intervention_id,
        }
        if previous_intervention_id is not None:
            query["previous_intervention_id"] = previous_intervention_id
        return AgentInterventionDocument.find_one(query).run()

    def find_by_key(
        self, project_id: str, session_id: str, idempotency_key: str
    ) -> AgentInterventionDocument | None:
        """The session's intervention recorded under this idempotency key."""
        return AgentInterventionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "idempotency_key": idempotency_key}
        ).run()

    def list_for_session(
        self, project_id: str, session_id: str, *, newest_first: bool = True
    ) -> list[AgentInterventionDocument]:
        """Every intervention of the session, newest first; in stored order without it."""
        return AgentInterventionDocument.find(
            {"project_id": project_id, "session_id": session_id},
            sort=[("created_at", SortDirection.DESCENDING)] if newest_first else None,
        ).run()

    def count_kept_by_session_id(self, session_id: str) -> int:
        """How many interventions of the session with this ID were not discarded."""
        return AgentInterventionDocument.find(
            {"session_id": session_id, "status": {"$ne": AgentInterventionStatus.DISCARDED.value}}
        ).count()

    def list_in_statuses(
        self, project_id: str, session_id: str, statuses: Collection[str]
    ) -> list[AgentInterventionDocument]:
        """The session's interventions in one of ``statuses``."""
        return AgentInterventionDocument.find(
            {"project_id": project_id, "session_id": session_id, "status": {"$in": list(statuses)}}
        ).run()

    # --- records --------------------------------------------------------------------------

    def insert_or_stored(self, doc: AgentInterventionDocument) -> AgentInterventionDocument:
        """Insert ``doc``, or return the record stored first under its idempotency key.

        Returns ``doc`` itself when it was inserted. Re-raises the duplicate-key error when no
        record holds the key, so a collision on another unique field is not hidden.
        """
        try:
            doc.insert()
        except DuplicateKeyError:
            existing = self.find_by_key(doc.project_id, doc.session_id, doc.idempotency_key)
            if existing is None:
                raise
            return existing
        return doc

    def insert_raw_if_absent(self, raw: Mapping[str, Any]) -> None:
        """Insert a raw intervention (as BSON) unless one with its ``intervention_id`` exists.

        Raises ``DuplicateRecordError`` when another record holds a unique key of it.
        """
        try:
            AgentInterventionDocument.get_collection().update_one(
                {"intervention_id": raw["intervention_id"]},
                {"$setOnInsert": dict(raw)},
                upsert=True,
            )
        except DuplicateKeyError as exc:
            raise DuplicateRecordError(str(exc)) from exc

    def append_event(self, intervention_id: str, event: Mapping[str, Any], *, keep: int) -> None:
        """Append one audit event (as BSON), keeping only the latest ``keep`` events."""
        AgentInterventionDocument.get_collection().update_one(
            {"intervention_id": intervention_id},
            {
                "$push": {"events": {"$each": [dict(event)], "$slice": -keep}},
                "$set": {"updated_at": now()},
            },
        )

    # --- state ----------------------------------------------------------------------------

    def set_from_status(
        self, intervention_id: str, from_status: str, fields: Mapping[str, Any]
    ) -> bool:
        """Set ``fields`` only while the intervention is in ``from_status``; whether it changed."""
        result = AgentInterventionDocument.get_collection().update_one(
            {"intervention_id": intervention_id, "status": from_status},
            {"$set": dict(fields)},
        )
        return int(result.modified_count) == 1

    def claim_response(
        self, intervention_id: str, response: Mapping[str, Any], *, at: datetime
    ) -> bool:
        """Record ``response`` (as BSON) on an open intervention: ``open`` -> ``responding``.

        False when the intervention is no longer open, so only one response is recorded.
        """
        claimed = AgentInterventionDocument.get_collection().find_one_and_update(
            {"intervention_id": intervention_id, "status": AgentInterventionStatus.OPEN.value},
            {
                "$set": {
                    "status": AgentInterventionStatus.RESPONDING.value,
                    "response": dict(response),
                    "responding_since": at,
                    "updated_at": at,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return claimed is not None

    def set_for_response(
        self,
        intervention_id: str,
        response_id: str,
        fields: Mapping[str, Any],
        *,
        status: str | None = None,
    ) -> None:
        """Set ``fields`` while the intervention holds response ``response_id``.

        With ``status``, only while the intervention is also in that status.
        """
        query: dict[str, Any] = {"intervention_id": intervention_id}
        if status is not None:
            query["status"] = status
        query["response.response_id"] = response_id
        AgentInterventionDocument.get_collection().update_one(query, {"$set": dict(fields)})

    def record_resume_outcome(
        self, intervention_id: str, outcome: Mapping[str, Any], *, at: datetime
    ) -> None:
        """Store how the resumed run ended (as BSON), unless an outcome is stored already."""
        AgentInterventionDocument.get_collection().update_one(
            {"intervention_id": intervention_id, "resume_outcome": None},
            {"$set": {"resume_outcome": dict(outcome), "updated_at": at}},
        )

    # --- Slack delivery -------------------------------------------------------------------

    def disable_notification(self, intervention_id: str) -> None:
        """Mark a pending or failed delivery disabled: Slack is not configured."""
        AgentInterventionDocument.get_collection().update_one(
            {
                "intervention_id": intervention_id,
                "notification.status": {"$in": ["pending", "failed"]},
            },
            {"$set": {"notification.status": AgentNotificationStatus.DISABLED.value}},
        )

    def lease_notification(
        self, intervention_id: str, *, at: datetime, lease_until: datetime, explicit: bool
    ) -> bool:
        """Take the delivery for one attempt when it is due; whether this attempt holds it.

        A delivery is due when its lease ran out, or, when pending, its next attempt is due.
        An ``explicit`` retry also takes a pending, failed, or disabled delivery at once.
        """
        due: list[dict[str, Any]] = [
            {"notification.status": "sending", "notification.lease_until": {"$lt": at}},
        ]
        if explicit:
            due.append({"notification.status": {"$in": ["pending", "failed", "disabled"]}})
        else:
            due.append(
                {
                    "notification.status": "pending",
                    "$or": [
                        {"notification.next_attempt_at": None},
                        {"notification.next_attempt_at": {"$lte": at}},
                    ],
                }
            )
        leased = AgentInterventionDocument.get_collection().find_one_and_update(
            {"intervention_id": intervention_id, "$or": due},
            {
                "$set": {
                    "notification.status": AgentNotificationStatus.SENDING.value,
                    "notification.lease_until": lease_until,
                    "notification.last_attempt_at": at,
                },
                "$inc": {"notification.attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        return leased is not None

    def set_notification(self, intervention_id: str, fields: Mapping[str, Any]) -> None:
        """Set delivery ``fields``, named as in ``notification`` (``status``, not the path)."""
        AgentInterventionDocument.get_collection().update_one(
            {"intervention_id": intervention_id},
            {"$set": {f"notification.{name}": value for name, value in fields.items()}},
        )

    def list_due_notifications(
        self, *, at: datetime, limit: int
    ) -> list[AgentInterventionDocument]:
        """Interventions whose delivery is due at ``at``: pending and due, or lease expired."""
        return AgentInterventionDocument.find(
            {
                "$or": [
                    {
                        "notification.status": "pending",
                        "$or": [
                            {"notification.next_attempt_at": None},
                            {"notification.next_attempt_at": {"$lte": at}},
                        ],
                    },
                    {
                        "notification.status": "sending",
                        "notification.lease_until": {"$lt": at},
                    },
                ]
            },
            limit=limit,
        ).run()

    # --- Forum thread ---------------------------------------------------------------------

    def lease_forum_thread(
        self, intervention_id: str, *, at: datetime, lease_until: datetime
    ) -> int | None:
        """Claim a due Forum thread attempt; its attempt number, or None when not due."""
        leased = AgentInterventionDocument.get_collection().find_one_and_update(
            {"intervention_id": intervention_id, **_forum_thread_due(at)},
            {
                "$set": {
                    "forum_thread.status": AgentForumThreadStatus.CREATING.value,
                    "forum_thread.lease_until": lease_until,
                    "forum_thread.last_attempt_at": at,
                },
                "$inc": {"forum_thread.attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if leased is None:
            return None
        return int(leased["forum_thread"]["attempts"])

    def finish_forum_thread(
        self, intervention_id: str, attempts: int, fields: Mapping[str, Any]
    ) -> bool:
        """Record an attempt's outcome and release its lease while attempt ``attempts`` holds it.

        ``fields`` are named as in ``forum_thread`` (``status``, not the path). Returns
        whether the attempt still held the claim.
        """
        result = AgentInterventionDocument.get_collection().update_one(
            {
                "intervention_id": intervention_id,
                "forum_thread.status": AgentForumThreadStatus.CREATING.value,
                "forum_thread.attempts": attempts,
            },
            {
                "$set": {
                    **{f"forum_thread.{name}": value for name, value in fields.items()},
                    "forum_thread.lease_until": None,
                }
            },
        )
        return int(result.matched_count) != 0

    def list_due_forum_threads(
        self, *, at: datetime, limit: int
    ) -> list[AgentInterventionDocument]:
        """Interventions whose Forum thread attempt is due at ``at``, earliest due first."""
        return AgentInterventionDocument.find(
            _forum_thread_due(at),
            sort=[("forum_thread.next_attempt_at", SortDirection.ASCENDING)],
            limit=limit,
        ).run()


def _forum_thread_due(at: datetime) -> dict[str, Any]:
    """A pending thread whose next attempt is due, or an attempt whose lease ran out."""
    return {
        "$or": [
            {
                "forum_thread.status": AgentForumThreadStatus.PENDING.value,
                "$or": [
                    {"forum_thread.next_attempt_at": None},
                    {"forum_thread.next_attempt_at": {"$lte": at}},
                ],
            },
            {
                "forum_thread.status": AgentForumThreadStatus.CREATING.value,
                "forum_thread.lease_until": {"$lt": at},
            },
        ]
    }


__all__ = ["AgentInterventionRecord", "MongoAgentInterventionRepository"]
