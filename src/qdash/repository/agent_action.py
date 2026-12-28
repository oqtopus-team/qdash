"""Reads and conditional writes of the actions an agent session records.

A ``run_task`` action is dispatched through a reservation: it is marked ``dispatching`` with
an unconfirmed token, the session gate is passed, and the reservation is confirmed. Every
write after the reservation names that token, so a request whose reservation was released as
abandoned changes nothing. This module owns those queries so the session services never touch
the persistence model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.calibration.agent_session import AgentActionDocument
from qdash.dbmodel.odm import SortDirection
from qdash.repository.agent_session import DuplicateRecordError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import datetime

# The fields a dispatch reservation holds; a release clears them all.
_RELEASED_DISPATCH = {
    "execution_status": "not_started",
    "dispatch_token": None,
    "dispatch_confirmed": None,
    "dispatch_reserved_at": None,
}


class MongoAgentActionRepository:
    """Find, record, and conditionally update the actions of agent sessions."""

    # --- reads ----------------------------------------------------------------------------

    def find(self, project_id: str, session_id: str, action_id: str) -> AgentActionDocument | None:
        """The session's action with this ID."""
        return AgentActionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "action_id": action_id}
        ).run()

    def find_by_id(self, action_id: str) -> AgentActionDocument | None:
        """The action with this ID, in any session; action IDs are unique."""
        return AgentActionDocument.find_one({"action_id": action_id}).run()

    def find_by_key(
        self, project_id: str, session_id: str, idempotency_key: str
    ) -> AgentActionDocument | None:
        """The session's action recorded under this idempotency key."""
        return AgentActionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "idempotency_key": idempotency_key}
        ).run()

    def list_for_session(self, project_id: str, session_id: str) -> list[AgentActionDocument]:
        """Every action of the session, oldest first."""
        return AgentActionDocument.find(
            {"project_id": project_id, "session_id": session_id},
            sort=[("created_at", SortDirection.ASCENDING)],
        ).run()

    def list_authorized_run_tasks(
        self, project_id: str, session_id: str
    ) -> list[AgentActionDocument]:
        """The session's authorized ``run_task`` actions, oldest first."""
        return AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_type": AgentActionType.RUN_TASK.value,
                "decision": AgentActionDecision.AUTHORIZED.value,
            },
            sort=[("created_at", SortDirection.ASCENDING)],
        ).run()

    def list_unsettled_run_tasks(
        self, project_id: str, session_id: str, *, settled: Collection[str]
    ) -> list[AgentActionDocument]:
        """The session's authorized ``run_task`` actions whose status is not in ``settled``."""
        return AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_type": AgentActionType.RUN_TASK.value,
                "decision": AgentActionDecision.AUTHORIZED.value,
                "execution_status": {"$nin": sorted(settled)},
            }
        ).run()

    def list_authorized_by_session_id(self, session_id: str) -> list[AgentActionDocument]:
        """The authorized actions of the session with this ID; session IDs are unique."""
        return AgentActionDocument.find(
            {"session_id": session_id, "decision": AgentActionDecision.AUTHORIZED.value}
        ).run()

    # --- records --------------------------------------------------------------------------

    def insert_raw_if_absent(self, raw: Mapping[str, Any]) -> None:
        """Insert a raw action record (as BSON) unless one with its ``action_id`` exists.

        Raises ``DuplicateRecordError`` when another record holds a unique key of it.
        """
        try:
            AgentActionDocument.get_collection().update_one(
                {"action_id": raw["action_id"]}, {"$setOnInsert": dict(raw)}, upsert=True
            )
        except DuplicateKeyError as exc:
            raise DuplicateRecordError(str(exc)) from exc

    def set_execution(self, action_id: str, *, execution_id: str, execution_status: str) -> None:
        """Record the QDash execution an action's operation resolved to.

        A targeted update, so it never overwrites a concurrent dispatch reservation.
        """
        AgentActionDocument.get_collection().update_one(
            {"action_id": action_id},
            {"$set": {"execution_id": execution_id, "execution_status": execution_status}},
        )

    # --- dispatch reservation -------------------------------------------------------------

    def reserve_dispatch(
        self, project_id: str, session_id: str, action_id: str, *, token: str, at: datetime
    ) -> bool:
        """Reserve a never-dispatched action for one dispatch; whether this request holds it."""
        reserved = AgentActionDocument.get_collection().find_one_and_update(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_id": action_id,
                "execution_status": "not_started",
            },
            {
                "$set": {
                    "execution_status": "dispatching",
                    "dispatch_token": token,
                    "dispatch_confirmed": False,
                    "dispatch_reserved_at": at,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return reserved is not None

    def release_dispatch(self, action_id: str, token: str) -> None:
        """Release an unconfirmed reservation; the action stays authorized for a later one."""
        AgentActionDocument.get_collection().update_one(
            {"action_id": action_id, "dispatch_token": token, "dispatch_confirmed": False},
            {"$set": dict(_RELEASED_DISPATCH)},
        )

    def confirm_dispatch(self, action_id: str, token: str) -> bool:
        """Confirm a reservation that is still unconfirmed; False when it was released."""
        confirmed = AgentActionDocument.get_collection().find_one_and_update(
            {
                "action_id": action_id,
                "dispatch_token": token,
                "execution_status": "dispatching",
                "dispatch_confirmed": False,
            },
            {"$set": {"dispatch_confirmed": True}},
            return_document=ReturnDocument.AFTER,
        )
        return confirmed is not None

    def set_for_dispatch(self, action_id: str, token: str, fields: Mapping[str, Any]) -> None:
        """Set ``fields`` (dotted paths allowed) while dispatch ``token`` holds the action."""
        AgentActionDocument.get_collection().update_one(
            {"action_id": action_id, "dispatch_token": token}, {"$set": dict(fields)}
        )

    def release_abandoned_dispatches(
        self, project_id: str, session_id: str, *, reserved_before: datetime
    ) -> None:
        """Release the session's unconfirmed reservations made before ``reserved_before``.

        Each release is a compare-and-set on the unconfirmed reservation, so a slow request
        that later tries to confirm it fails instead of running.
        """
        AgentActionDocument.get_collection().update_many(
            {
                "project_id": project_id,
                "session_id": session_id,
                "execution_status": "dispatching",
                "dispatch_confirmed": False,
                "dispatch_reserved_at": {"$lt": reserved_before},
            },
            {"$set": dict(_RELEASED_DISPATCH)},
        )


__all__ = ["MongoAgentActionRepository"]
