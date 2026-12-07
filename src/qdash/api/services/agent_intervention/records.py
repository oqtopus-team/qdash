"""Reads and appends on the intervention collection shared by the intervention services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import HTTPException

from qdash.api.services.agent_session_gate import to_bson
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import AgentInterventionEvent
from qdash.dbmodel.agent_session import AgentInterventionDocument

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pymongo.collection import Collection

MAX_EVENTS = 100


def intervention_collection() -> Collection[dict[str, Any]]:
    """The raw collection, for the conditional updates that decide an intervention's state."""
    return AgentInterventionDocument.get_motor_collection()


def find_intervention(query: Mapping[str, Any]) -> AgentInterventionDocument | None:
    """The one intervention matching ``query``, or None."""
    return cast(
        "AgentInterventionDocument | None", AgentInterventionDocument.find_one(dict(query)).run()
    )


def reload_intervention(intervention_id: str) -> AgentInterventionDocument:
    """Read back an intervention this request has just written."""
    doc = find_intervention({"intervention_id": intervention_id})
    if doc is None:
        raise HTTPException(status_code=500, detail="Agent intervention record disappeared")
    return doc


def push_event(intervention_id: str, actor: str, kind: str, detail: str = "") -> None:
    """Append one audit event, keeping only the latest ``MAX_EVENTS``."""
    event = AgentInterventionEvent(at=now(), actor=actor, kind=kind, detail=detail[:500])
    intervention_collection().update_one(
        {"intervention_id": intervention_id},
        {
            "$push": {"events": {"$each": [to_bson(event.model_dump())], "$slice": -MAX_EVENTS}},
            "$set": {"updated_at": now()},
        },
    )
