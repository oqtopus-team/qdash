"""Create, read, list and stop agent sessions."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException, status
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.api.schemas.agent_session import (
    AgentSessionResponse,
    ListAgentSessionsResponse,
    StopAgentSessionResponse,
)
from qdash.api.services.agent_parameter_update import paused_session_overlap
from qdash.api.services.agent_session.mappers import session_response
from qdash.api.services.agent_session.records import LIST_SESSIONS_SCAN_LIMIT
from qdash.api.services.agent_session_gate import (
    admit_calibration_child,
    end_notification_update,
    expire_session_if_due,
    given,
    in_flight_operations,
    load_agent_session,
    materialize_pending_action,
    materialize_pending_intervention,
    reject_calibration_child,
    settle_calibration_admission,
    to_bson,
)
from qdash.api.services.agent_session_notifications import initial_start_notification
from qdash.api.services.calibration_session_service import CalibrationSessionService
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentAutonomy,
    AgentSessionLifecycleEvent,
    AgentSessionStatus,
    AgentSessionStopRecord,
)
from qdash.datamodel.calibration_session import (
    CalibrationAdmission,
    CalibrationChildKind,
    CalibrationRunKind,
)
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.odm import SortDirection
from qdash.repository.calibration_run import (
    automatic_objective,
    insert_or_load_automatic_session,
)

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import (
        CreateAgentSessionRequest,
        StopAgentSessionRequest,
    )
    from qdash.api.services.agent_intervention import AgentInterventionService

# A stop retries its compare-and-set this often while other writes change the session.
STOP_ATTEMPTS = 5


def create_session(
    *,
    project_id: str,
    username: str,
    body: CreateAgentSessionRequest,
    notifications_enabled: bool,
) -> AgentSessionResponse:
    """Create an immutable authorization scope for one local agent."""
    chip = ChipDocument.find_one({"project_id": project_id, "chip_id": body.chip_id}).run()
    if chip is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chip '{body.chip_id}' not found",
        )

    # An auto session acts without per-call approval, so it must not start work a paused
    # session of the same user is waiting on a person for.
    paused = (
        paused_session_overlap(project_id, body.chip_id, username, body.policy.qids)
        if body.policy.autonomy == AgentAutonomy.AUTO
        else None
    )
    if paused is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Your agent session {paused.session_id} on {body.chip_id} is paused for "
                f"a person (intervention {paused.active_intervention_id}) and covers "
                "these qubits. A new session would bypass that pause; wait for the "
                "answer, or have the paused session stopped, first."
            ),
        )
    policy = body.policy.model_copy(
        update={
            "qids": list(dict.fromkeys(body.policy.qids)),
            "allowed_tasks": list(dict.fromkeys(body.policy.allowed_tasks)),
            "allowed_actions": list(dict.fromkeys(body.policy.allowed_actions)),
        }
    )
    session_id = str(uuid4())
    calibration = CalibrationSessionService()
    calibration_session_id = body.calibration_session_id
    if calibration_session_id is None:
        # A session started without a calibration session gets an automatic one, so the
        # runs its actions launch are recorded with a purpose like every other run. It is
        # created after the checks above, and the start is reserved and admitted in it
        # exactly as in a named one; the relation grants nothing.
        calibration_session_id = insert_or_load_automatic_session(
            calibration_session_id=f"cs-auto-{uuid4().hex}",
            project_id=project_id,
            chip_id=body.chip_id,
            username=username,
            objective=automatic_objective(CalibrationRunKind.AGENT_ACTION, body.skill_name or ""),
        ).calibration_session_id
    # Checked and reserved in the calibration session before the session exists; the
    # relation grants nothing, so the policy above stays the only authority.
    reservation = calibration.reserve_child(
        project_id=project_id,
        calibration_session_id=calibration_session_id,
        chip_id=body.chip_id,
        username=username,
        kind=CalibrationChildKind.AGENT_SESSION,
        child_id=session_id,
    )
    try:
        timestamp = now()
        doc = AgentSessionDocument(
            session_id=session_id,
            project_id=project_id,
            chip_id=body.chip_id,
            created_by=username,
            policy=policy,
            skill_name=body.skill_name,
            skill_version=body.skill_version,
            skill_hash=body.skill_hash,
            model=body.model,
            expires_at=timestamp + timedelta(seconds=body.expires_in_seconds),
            created_at=timestamp,
            updated_at=timestamp,
            # Stored with the session, so the start message survives a crash after insert.
            start_notification=initial_start_notification(notifications_enabled),
            calibration_session_id=calibration_session_id,
            # Written unadmitted: no operation passes until the reservation is finalized.
            calibration_admission=CalibrationAdmission.PENDING,
            calibration_reservation_id=reservation.reservation_id,
            records_runs=True,
        )
    except BaseException:
        calibration.release_child(
            project_id=project_id,
            calibration_session_id=calibration_session_id,
            reservation_id=reservation.reservation_id,
        )
        raise
    try:
        doc.insert()
    except DuplicateKeyError:
        # Not written: nothing can run in it.
        calibration.release_child(
            project_id=project_id,
            calibration_session_id=calibration_session_id,
            reservation_id=reservation.reservation_id,
        )
        raise
    # Any other insert failure leaves the reservation pending: whether the session was
    # written is unknown, and a close reports it until it is found or acknowledged. A
    # session written meanwhile stays unadmitted until a load decides it.
    finalized = calibration.finalize_child(
        project_id=project_id,
        calibration_session_id=calibration_session_id,
        reservation_id=reservation.reservation_id,
        admit=True,
    )
    # A crash here leaves the session pending; its next load reads the finalized
    # reservation from the calibration session and admits it, or rejects it.
    if not finalized:
        # The calibration session was closed before the start was finalized. The
        # session was never admitted, so nothing ran in it; reject and cancel it.
        reject_calibration_child(doc, actor=username)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Calibration session {calibration_session_id} was closed before "
                f"agent session {session_id} was admitted; it was rejected and "
                "cancelled before it could operate. Start a new calibration session."
            ),
        )
    admit_calibration_child(doc)
    return session_response(doc)


def get_session(*, project_id: str, session_id: str) -> AgentSessionResponse:
    """Get the authoritative state for an agent session."""
    return session_response(load_agent_session(project_id, session_id))


def list_sessions(
    *,
    project_id: str,
    chip_id: str | None = None,
    created_by: str | None = None,
    statuses: list[AgentSessionStatus] | None = None,
    limit: int = 20,
) -> ListAgentSessionsResponse:
    """List a project's sessions, newest first, with expiry and pending pauses applied.

    Each listed session is settled the way a single read settles it, so a session past
    its expiry is reported as ``expired`` and a pause a crash left half written is
    finished before its status is filtered.
    """
    query: dict[str, Any] = {"project_id": project_id}
    if given(chip_id):
        query["chip_id"] = chip_id
    if given(created_by):
        query["created_by"] = created_by
    wanted = set(statuses or [])
    if wanted:
        stored = {wanted_status.value for wanted_status in wanted}
        if AgentSessionStatus.EXPIRED in wanted:
            # A stored active or paused session may be past its expiry.
            stored |= {
                AgentSessionStatus.ACTIVE.value,
                AgentSessionStatus.WAITING_FOR_HUMAN.value,
            }
        query["status"] = {"$in": sorted(stored)}
    docs = (
        AgentSessionDocument.find(query)
        .sort([("created_at", SortDirection.DESCENDING)])
        .limit(LIST_SESSIONS_SCAN_LIMIT)
        .run()
    )
    items: list[AgentSessionResponse] = []
    for doc in docs:
        settle_calibration_admission(doc)
        materialize_pending_action(doc)
        materialize_pending_intervention(doc)
        expire_session_if_due(doc)
        if wanted and doc.status not in wanted:
            continue
        items.append(session_response(doc))
        if len(items) >= limit:
            break
    return ListAgentSessionsResponse(items=items, total=len(items))


def stop_session(
    *,
    project_id: str,
    session_id: str,
    username: str,
    body: StopAgentSessionRequest,
    interventions: AgentInterventionService,
) -> StopAgentSessionResponse:
    """End an active or paused session's authority on a person's request.

    One compare-and-set on the session's status and state version moves it to
    ``cancelled`` and stores who stopped it, why, and the end message, so no operation
    passes the session gate after it: no measurement is dispatched, no candidate is
    committed or applied, and no resume is claimed. An operation that passed the gate
    before the stop is not cancelled; it is reported in ``in_flight``. A session that
    already ended is left as it is (``already_ended``), and repeating a stop with its
    key returns ``already_stopped``.
    """
    session = load_agent_session(project_id, session_id)
    outcome: str | None = None
    for _ in range(STOP_ATTEMPTS):
        stop = session.stop
        if stop is not None and stop.idempotency_key == body.idempotency_key:
            if stop.reason != body.reason or stop.stopped_by != username:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key was already used for a different stop",
                )
            outcome = "already_stopped"
            break
        if session.status not in (
            AgentSessionStatus.ACTIVE,
            AgentSessionStatus.WAITING_FOR_HUMAN,
        ):
            outcome = "already_ended"
            break
        timestamp = now()
        record = AgentSessionStopRecord(
            stopped_by=username,
            stopped_at=timestamp,
            reason=body.reason,
            idempotency_key=body.idempotency_key,
            status_before=session.status,
            state_version=session.state_version + 1,
        )
        updated = AgentSessionDocument.get_motor_collection().find_one_and_update(
            {
                "project_id": project_id,
                "session_id": session_id,
                "status": session.status.value,
                "state_version": session.state_version,
            },
            {
                "$set": {
                    "status": AgentSessionStatus.CANCELLED.value,
                    "active_intervention_id": None,
                    "updated_at": timestamp,
                    "stop": to_bson(record.model_dump()),
                    # The end message is stored by the same update that ends the session.
                    **end_notification_update(
                        session, AgentSessionLifecycleEvent.CANCELLED, actor=username
                    ),
                },
                "$inc": {"state_version": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            outcome = "stopped"
            break
        # Another write changed the session first; decide again on what it stored.
        session = load_agent_session(project_id, session_id)
    if outcome is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The session kept changing while it was being stopped; send the stop again",
        )
    session = load_agent_session(project_id, session_id)
    closed = interventions.close_for_stopped_session(session)
    return StopAgentSessionResponse.model_validate(
        {
            "outcome": outcome,
            "session": session_response(session),
            "in_flight": in_flight_operations(project_id, session_id),
            "closed_intervention_ids": closed,
        }
    )
