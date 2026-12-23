"""The intervention repository shared by the intervention services, and its common reads."""

from __future__ import annotations

from fastapi import HTTPException

from qdash.api.services.calibration_session.agent_gate import to_bson
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import AgentInterventionEvent
from qdash.repository.agent_intervention import (
    AgentInterventionRecord,
    MongoAgentInterventionRepository,
)

MAX_EVENTS = 100

# The repository the intervention modules use when their caller injects none.
interventions = MongoAgentInterventionRepository()


def reload_intervention(
    intervention_id: str, repository: MongoAgentInterventionRepository | None = None
) -> AgentInterventionRecord:
    """Read back an intervention this request has just written."""
    doc = (repository or interventions).find(intervention_id)
    if doc is None:
        raise HTTPException(status_code=500, detail="Agent intervention record disappeared")
    return doc


def push_event(
    intervention_id: str,
    actor: str,
    kind: str,
    detail: str = "",
    *,
    repository: MongoAgentInterventionRepository | None = None,
) -> None:
    """Append one audit event, keeping only the latest ``MAX_EVENTS``."""
    event = AgentInterventionEvent(at=now(), actor=actor, kind=kind, detail=detail[:500])
    (repository or interventions).append_event(
        intervention_id, to_bson(event.model_dump()), keep=MAX_EVENTS
    )
