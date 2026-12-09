"""Finish or roll back what a crashed or concurrent request left half applied.

A response is written in a ``responding`` state before the session update that decides it,
and a runner's claim reactivates the session before it finishes the record. Any later read
settles such a record from the session's state, and a stop request closes the records that
nothing can answer or resume any more.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from qdash.api.services.agent_intervention.records import (
    intervention_collection,
    push_event,
    reload_intervention,
)
from qdash.api.services.agent_session_gate import given
from qdash.common.utils.datetime import ensure_timezone, now
from qdash.datamodel.agent_session import (
    AgentInterventionDecision,
    AgentInterventionStatus,
    AgentSessionStatus,
)
from qdash.dbmodel.agent_session import AgentInterventionDocument

if TYPE_CHECKING:
    from qdash.dbmodel.agent_session import AgentSessionDocument

# A response or claim older than this is treated as abandoned by a crashed request.
RESPONDING_TIMEOUT = timedelta(seconds=60)

# The statuses a stop request closes: nothing answers or resumes them once it ended.
CLOSED_BY_STOP = (AgentInterventionStatus.OPEN, AgentInterventionStatus.RESUME_AUTHORIZED)


def close_for_stop(doc: AgentInterventionDocument, session: AgentSessionDocument) -> bool:
    """Close one open or resume-authorized record of a session a stop request ended."""
    stop = session.stop
    if (
        stop is None
        or session.status != AgentSessionStatus.CANCELLED
        or doc.status not in CLOSED_BY_STOP
    ):
        return False
    result = intervention_collection().update_one(
        {"intervention_id": doc.intervention_id, "status": doc.status.value},
        {"$set": {"status": AgentInterventionStatus.STOPPED.value, "updated_at": now()}},
    )
    if result.modified_count != 1:
        return False
    push_event(
        doc.intervention_id,
        stop.stopped_by,
        "session_stopped",
        f"{stop.stopped_by} stopped the session: {stop.reason}",
    )
    return True


def close_for_stopped_session(session: AgentSessionDocument) -> list[str]:
    """Close the session's open and resume-authorized records after a stop request.

    Idempotent. A record that was being answered when the stop won is rolled back to
    ``open`` by its response and closed by the next load (``settle``).
    """
    if session.stop is None or session.status != AgentSessionStatus.CANCELLED:
        return []
    docs = AgentInterventionDocument.find(
        {
            "project_id": session.project_id,
            "session_id": session.session_id,
            "status": {"$in": [status.value for status in CLOSED_BY_STOP]},
        }
    ).run()
    return [doc.intervention_id for doc in docs if close_for_stop(doc, session)]


def settle(
    doc: AgentInterventionDocument, session: AgentSessionDocument
) -> AgentInterventionDocument:
    """Finish or roll back a response or claim that a crashed request left half applied."""
    timestamp = now()
    if close_for_stop(doc, session):
        return reload_intervention(doc.intervention_id)
    if doc.status == AgentInterventionStatus.RESPONDING and doc.response is not None:
        response = doc.response
        if session.intervention_resolution_id == response.response_id:
            intervention_collection().update_one(
                {"intervention_id": doc.intervention_id, "status": "responding"},
                {
                    "$set": {
                        "status": status_after_response(doc, response.decision).value,
                        "responding_since": None,
                        "updated_at": timestamp,
                    }
                },
            )
            return reload_intervention(doc.intervention_id)
        since = ensure_timezone(doc.responding_since)
        if since is None or since + RESPONDING_TIMEOUT <= timestamp:
            intervention_collection().update_one(
                {
                    "intervention_id": doc.intervention_id,
                    "status": "responding",
                    "response.response_id": response.response_id,
                },
                {
                    "$set": {
                        "status": AgentInterventionStatus.OPEN.value,
                        "response": None,
                        "responding_since": None,
                        "updated_at": timestamp,
                    }
                },
            )
            return reload_intervention(doc.intervention_id)
    if (
        doc.status == AgentInterventionStatus.RESUME_AUTHORIZED
        and doc.response is not None
        and session.intervention_resolution_id == doc.response.response_id
        and given(session.resume_claim_key)
        and session.active_intervention_id is None
        and session.status != AgentSessionStatus.WAITING_FOR_HUMAN
    ):
        # The runner's claim reactivated the session but did not finish the record.
        intervention_collection().update_one(
            {"intervention_id": doc.intervention_id, "status": "resume_authorized"},
            {
                "$set": {
                    "status": AgentInterventionStatus.RESUMED.value,
                    "resume_claim_key": session.resume_claim_key,
                    "resumed_at": session.updated_at,
                    "updated_at": timestamp,
                }
            },
        )
        return reload_intervention(doc.intervention_id)
    # A pausing record is only written after the update that paused the session for it,
    # so there is no record whose pause can still be missing.
    return doc


def status_after_response(
    doc: AgentInterventionDocument, decision: AgentInterventionDecision
) -> AgentInterventionStatus:
    if decision == AgentInterventionDecision.STOP:
        return AgentInterventionStatus.STOPPED
    if doc.checkpoint is None:
        return AgentInterventionStatus.RESUMED
    return AgentInterventionStatus.RESUME_AUTHORIZED
