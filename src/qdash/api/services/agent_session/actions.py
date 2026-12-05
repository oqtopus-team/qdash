"""Propose, list and read the actions of an agent session."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from fastapi import HTTPException, status
from pymongo import ReturnDocument

from qdash.api.schemas.agent_session import AgentActionResponse, ListAgentActionsResponse
from qdash.api.services.agent_parameter_update import BASELINE_METADATA_KEY, record_baseline
from qdash.api.services.agent_session.mappers import action_response, request_hash
from qdash.api.services.agent_session.proposals import (
    autonomous_step_refusal,
    checked_qubit_rounds,
    policy_rejection,
)
from qdash.api.services.agent_session.records import (
    get_action_document,
    refresh_action_execution,
)
from qdash.api.services.agent_session_gate import (
    ADMITTED_FILTER,
    autonomous_session_refusal,
    end_notification_update,
    load_agent_session,
    operation_refusal,
    raw_document,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentActionDecision,
    AgentActionType,
    AgentSessionLifecycleEvent,
    AgentSessionStatus,
)
from qdash.dbmodel.agent_session import AgentActionDocument, AgentSessionDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import SubmitAgentActionRequest
    from qdash.api.services.agent_intervention import AgentInterventionService
    from qdash.api.services.agent_parameter_update import CandidatesOf

_KEY_REUSED = "Idempotency key was already used for a different action"


def _by_idempotency_key(
    project_id: str, session_id: str, body: SubmitAgentActionRequest, digest: str
) -> AgentActionResponse | None:
    """The action an earlier request with this key wrote, or None when there is none."""
    existing = AgentActionDocument.find_one(
        {
            "project_id": project_id,
            "session_id": session_id,
            "idempotency_key": body.idempotency_key,
        }
    ).run()
    if existing is None:
        return None
    if existing.request_hash != digest:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_KEY_REUSED)
    return action_response(existing)


def submit_action(
    *,
    project_id: str,
    session_id: str,
    body: SubmitAgentActionRequest,
    username: str,
    interventions: AgentInterventionService,
    candidates_of: CandidatesOf,
) -> AgentActionResponse:
    """Validate, serialize, and audit an action proposal without executing it."""
    digest = request_hash(body)
    replayed = _by_idempotency_key(project_id, session_id, body, digest)
    if replayed is not None:
        return replayed

    session = load_agent_session(project_id, session_id)
    # Loading the session writes the action of a request_human that crashed after it
    # paused the session, so a retry finds it here.
    recovered = _by_idempotency_key(project_id, session_id, body, digest)
    if recovered is not None:
        return recovered
    if body.autonomous:
        autonomous_session_refusal(session, username)
    if session.pending_action is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The session's previous action record is still being written; retry",
        )
    operation_refusal(session)
    if body.expected_state_version != session.state_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Agent session state version mismatch: "
                f"expected {body.expected_state_version}, current {session.state_version}"
            ),
        )
    qubit_rejection = checked_qubit_rounds(project_id, session, body)
    if body.autonomous:
        autonomous_step_refusal(project_id, session, body, candidates_of)

    rejection = policy_rejection(session, body) or qubit_rejection
    rejected = rejection is not None
    decision = AgentActionDecision.REJECTED if rejected else AgentActionDecision.AUTHORIZED
    reason = rejection or "Action authorized by the session policy; execution has not started"
    next_status: AgentSessionStatus = session.status
    if decision == AgentActionDecision.AUTHORIZED:
        if body.action_type == AgentActionType.REQUEST_HUMAN:
            next_status = AgentSessionStatus.WAITING_FOR_HUMAN
        elif body.action_type == AgentActionType.COMPLETE_SESSION:
            next_status = AgentSessionStatus.COMPLETED

    timestamp = now()
    action_id = str(uuid4())
    session_update: dict[str, Any] = {"status": next_status.value, "updated_at": timestamp}
    if next_status == AgentSessionStatus.COMPLETED:
        # The end message is stored by the same update that ends the session.
        session_update |= end_notification_update(
            session,
            AgentSessionLifecycleEvent.COMPLETED,
            actor=username or session.created_by,
        )
    increments = {"state_version": 1, "action_count": 1}
    intervention = None
    metadata: dict[str, str] = {}
    if next_status == AgentSessionStatus.WAITING_FOR_HUMAN:
        # A request for a person does not use the measurement budget.
        intervention = interventions.build_request_human(
            session=session,
            action_id=action_id,
            username=username or session.created_by,
            diagnosis=body.diagnosis,
            model=body.model,
        )
        metadata = {"intervention_id": intervention.intervention_id}
        increments = {"state_version": 1}
    action = AgentActionDocument(
        action_id=action_id,
        session_id=session_id,
        project_id=project_id,
        idempotency_key=body.idempotency_key,
        request_hash=digest,
        action_type=body.action_type,
        task_name=body.task_name,
        qids=list(dict.fromkeys(body.qids)),
        parameter_overrides=body.parameter_overrides,
        diagnosis=body.diagnosis,
        decision=decision,
        reason=reason,
        state_version_before=session.state_version,
        state_version_after=session.state_version + 1,
        created_at=timestamp,
        metadata=metadata,
    )
    if username:
        # The authenticated account that proposed the action, for the audit timeline.
        action.metadata["submitted_by"] = username
    if body.model is not None:
        # The model the client host reported for this proposal; provenance only.
        action.metadata["model"] = body.model.model_dump(mode="json")
    if body.autonomous:
        action.metadata["autonomous"] = True
        if body.repeat_of_action_id is not None:
            action.metadata["repeat_of_action_id"] = body.repeat_of_action_id
        if decision == AgentActionDecision.AUTHORIZED and (
            body.action_type == AgentActionType.RUN_TASK
        ):
            # The stored values this measurement starts from; an autonomous commit of its
            # result writes only while the stored value is still exactly this one.
            baseline = record_baseline(session, body.task_name, body.qids[0] if body.qids else None)
            if baseline is not None:
                action.metadata[BASELINE_METADATA_KEY] = baseline
    if intervention is not None:
        # The pause and both records are one session update; the records are written
        # from it below, or by the next load of the session after a crash.
        session_update |= interventions.pause_update(intervention, action=action)
    else:
        # The count and the record are one session update; the record is written from
        # it below, or by the next load of the session after a crash.
        session_update["pending_action"] = raw_document(action)
    updated = AgentSessionDocument.get_motor_collection().find_one_and_update(
        {
            "project_id": project_id,
            "session_id": session_id,
            "status": AgentSessionStatus.ACTIVE.value,
            "state_version": session.state_version,
            **ADMITTED_FILTER,
            "pending_action": None,
        },
        {"$set": session_update, "$inc": increments},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent session changed while the action was being authorized",
        )
    # Loading the session writes the stored records.
    load_agent_session(project_id, session_id)
    written = AgentActionDocument.find_one({"action_id": action_id}).run()
    if written is None:
        raise HTTPException(status_code=500, detail="Agent action record was not written")
    return action_response(written)


def list_actions(*, project_id: str, session_id: str) -> ListAgentActionsResponse:
    """List the ordered audit trail for one agent session."""
    load_agent_session(project_id, session_id)
    query = AgentActionDocument.find(
        {"project_id": project_id, "session_id": session_id},
        sort=[("created_at", SortDirection.ASCENDING)],
    )
    docs = cast("list[AgentActionDocument]", query.run())
    refreshed = [refresh_action_execution(doc) for doc in docs]
    return ListAgentActionsResponse(
        items=[action_response(doc) for doc in refreshed],
        total=len(refreshed),
    )


def get_action(*, project_id: str, session_id: str, action_id: str) -> AgentActionResponse:
    """Get one action and its current dispatch status."""
    action = get_action_document(project_id, session_id, action_id)
    return action_response(refresh_action_execution(action))
