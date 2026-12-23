"""Finish or roll back what a crashed or concurrent request left half applied.

A response is written in a ``responding`` state before the session update that decides it,
and a runner's claim reactivates the session before it finishes the record. Any later read
settles such a record from the session's state, and a stop request closes the records that
nothing can answer or resume any more.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_intervention.records import (
    interventions,
    push_event,
    reload_intervention,
)
from qdash.api.services.calibration_session.agent_gate import given
from qdash.common.utils.datetime import ensure_timezone, now
from qdash.datamodel.agent_session import (
    AgentInterventionDecision,
    AgentInterventionStatus,
    AgentSessionStatus,
)

if TYPE_CHECKING:
    from qdash.repository.agent_intervention import (
        AgentInterventionRecord,
        MongoAgentInterventionRepository,
    )
    from qdash.repository.agent_session import AgentSessionRecord

# A response or claim older than this is treated as abandoned by a crashed request.
RESPONDING_TIMEOUT = timedelta(seconds=60)

# The statuses a stop request closes: nothing answers or resumes them once it ended.
CLOSED_BY_STOP = (AgentInterventionStatus.OPEN, AgentInterventionStatus.RESUME_AUTHORIZED)


def close_for_stop(
    doc: AgentInterventionRecord,
    session: AgentSessionRecord,
    *,
    repository: MongoAgentInterventionRepository | None = None,
) -> bool:
    """Close one open or resume-authorized record of a session a stop request ended."""
    repo = repository or interventions
    stop = session.stop
    if (
        stop is None
        or session.status != AgentSessionStatus.CANCELLED
        or doc.status not in CLOSED_BY_STOP
    ):
        return False
    if not repo.set_from_status(
        doc.intervention_id,
        doc.status.value,
        {"status": AgentInterventionStatus.STOPPED.value, "updated_at": now()},
    ):
        return False
    push_event(
        doc.intervention_id,
        stop.stopped_by,
        "session_stopped",
        f"{stop.stopped_by} stopped the session: {stop.reason}",
        repository=repo,
    )
    return True


def close_for_stopped_session(
    session: AgentSessionRecord, *, repository: MongoAgentInterventionRepository | None = None
) -> list[str]:
    """Close the session's open and resume-authorized records after a stop request.

    Idempotent. A record that was being answered when the stop won is rolled back to
    ``open`` by its response and closed by the next load (``settle``).
    """
    if session.stop is None or session.status != AgentSessionStatus.CANCELLED:
        return []
    repo = repository or interventions
    docs = repo.list_in_statuses(
        session.project_id, session.session_id, [status.value for status in CLOSED_BY_STOP]
    )
    return [doc.intervention_id for doc in docs if close_for_stop(doc, session, repository=repo)]


def settle(
    doc: AgentInterventionRecord,
    session: AgentSessionRecord,
    *,
    repository: MongoAgentInterventionRepository | None = None,
) -> AgentInterventionRecord:
    """Finish or roll back a response or claim that a crashed request left half applied."""
    repo = repository or interventions
    timestamp = now()
    if close_for_stop(doc, session, repository=repo):
        return reload_intervention(doc.intervention_id, repo)
    if doc.status == AgentInterventionStatus.RESPONDING and doc.response is not None:
        response = doc.response
        if session.intervention_resolution_id == response.response_id:
            repo.set_from_status(
                doc.intervention_id,
                "responding",
                {
                    "status": status_after_response(doc, response.decision).value,
                    "responding_since": None,
                    "updated_at": timestamp,
                },
            )
            return reload_intervention(doc.intervention_id, repo)
        since = ensure_timezone(doc.responding_since)
        if since is None or since + RESPONDING_TIMEOUT <= timestamp:
            repo.set_for_response(
                doc.intervention_id,
                response.response_id,
                {
                    "status": AgentInterventionStatus.OPEN.value,
                    "response": None,
                    "responding_since": None,
                    "updated_at": timestamp,
                },
                status="responding",
            )
            return reload_intervention(doc.intervention_id, repo)
    if (
        doc.status == AgentInterventionStatus.RESUME_AUTHORIZED
        and doc.response is not None
        and session.intervention_resolution_id == doc.response.response_id
        and given(session.resume_claim_key)
        and session.active_intervention_id is None
        and session.status != AgentSessionStatus.WAITING_FOR_HUMAN
    ):
        # The runner's claim reactivated the session but did not finish the record.
        repo.set_from_status(
            doc.intervention_id,
            "resume_authorized",
            {
                "status": AgentInterventionStatus.RESUMED.value,
                "resume_claim_key": session.resume_claim_key,
                "resumed_at": session.updated_at,
                "updated_at": timestamp,
            },
        )
        return reload_intervention(doc.intervention_id, repo)
    # A pausing record is only written after the update that paused the session for it,
    # so there is no record whose pause can still be missing.
    return doc


def status_after_response(
    doc: AgentInterventionRecord, decision: AgentInterventionDecision
) -> AgentInterventionStatus:
    if decision == AgentInterventionDecision.STOP:
        return AgentInterventionStatus.STOPPED
    if doc.checkpoint is None:
        return AgentInterventionStatus.RESUMED
    return AgentInterventionStatus.RESUME_AUTHORIZED
