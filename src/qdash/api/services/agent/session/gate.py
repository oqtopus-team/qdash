"""The execution barrier that every agent-session mutation honors.

MongoDB deployments of QDash are standalone servers, so no multi-document transaction is
available. The barrier is therefore built from single-document compare-and-set updates on
the session document, which MongoDB applies one at a time:

- A pause (an intervention, or an authorized ``request_human``) is one update that moves the
  session from ``active`` to ``waiting_for_human``, points it at the intervention, and stores
  the intervention record (and, for ``request_human``, the action record) as a pending
  payload. The separate records are written from that payload afterwards. Any load of the
  session writes a payload that a crash left behind, so a pause never exists without its
  record, and a record never exists without its pause.
- A submitted action is counted (state version and budget) by one update that also stores
  the action record as a pending payload; the record is written from it afterwards, and any
  load of the session writes a payload a crash left behind. A load therefore never returns
  a state version whose action is missing from the action collection, and the checks a
  submission makes on the session's history and its state-version compare-and-set are one
  decision.
- Every operation that reaches hardware, the backend, or calibration state first marks its
  own record as reserved, then passes a gate update on the session that matches only an
  ``active`` session, then confirms its reservation. An operation that passed the gate before
  a pause is in flight; one that reaches the gate after a pause is refused and released.
- A resume reads the in-flight records only while the session is paused, so no new
  operation can pass the gate between that read and the resume update.

A session's end (``completed``, ``cancelled``, ``expired``) is one update guarded by the
session's current status. Only one end update can match, so a session has one logical end
event, which the caller that made it emits to plugin hooks (``agent_plugin_events``). The
write that inserts a pause's intervention record announces it the same way.

A session created in a calibration session is written with ``calibration_admission``
``pending``, and every gate update and operational check refuses it until the reservation it
rests on is finalized in the calibration session (``settle_calibration_admission``). The
outcome is read from the calibration session, where finalizing records the reservation in the
same update that removes it, so a crash between that update and the session's own admission
write is recovered by the next load. A session with no admission (created alone) is never
checked.

A reservation that never passed the gate (its request crashed) is released after
``ABANDONED_RESERVATION_TIMEOUT``. A confirmed reservation whose request crashed is never
released automatically, because QDash cannot tell whether the operation started.

This module owns the gate update and the refusals. Loading a session, writing pending
records, settling its admission, and listing in-flight operations live in
``qdash.api.services.calibration_session.agent_gate``, which the calibration session shares.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from qdash.api.services.calibration_session.agent_gate import (
    ADMITTED_FILTER,
    in_flight_operations,
    session_repo,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import AgentAutonomy, AgentSessionStatus
from qdash.datamodel.calibration_session import CalibrationAdmission

if TYPE_CHECKING:
    from qdash.repository.agent_session import AgentSessionRecord


def admission_refusal(session: AgentSessionRecord) -> None:
    """Refuse an operation of a session whose calibration admission is not granted.

    Call it, with the status check, wherever an operation is admitted; the gate updates repeat
    it with ``ADMITTED_FILTER``. A session with no admission passes.
    """
    admission = session.calibration_admission
    if admission == CalibrationAdmission.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Agent session {session.session_id} is not admitted yet: its start in "
                f"calibration session {session.calibration_session_id} has not been "
                "finalized, so it cannot operate. Retry after its creation returns."
            ),
        )
    if admission == CalibrationAdmission.REJECTED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Agent session {session.session_id} was rejected: calibration session "
                f"{session.calibration_session_id} was closed before its start was "
                "finalized, so it never operates. Start a new calibration session."
            ),
        )


def operation_refusal(session: AgentSessionRecord) -> None:
    """Refuse an operation of a session that is not active or whose admission is not granted."""
    if session.status != AgentSessionStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Agent session is not active: {session.status.value}",
        )
    admission_refusal(session)


def autonomous_session_refusal(session: AgentSessionRecord, username: str) -> None:
    """Refuse an autonomous request unless the signed-in user approved this ``auto`` session.

    An autonomous request runs without a per-call approval, so it relies on the approval the
    session's creator gave once. ``username`` is the authenticated user of the request, never
    a value the agent supplies; an empty one is refused.
    """
    if not username or username != session.created_by:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Autonomous steps run only in an agent session the signed-in user created; "
                f"this session belongs to {session.created_by}. Use the reviewed tools, "
                "approved per call, or a session you approve."
            ),
        )
    if session.policy.autonomy != AgentAutonomy.AUTO:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The session was approved with autonomy "
                f"{session.policy.autonomy.value}; autonomous steps need autonomy auto"
            ),
        )


def pass_execution_gate(project_id: str, session_id: str) -> bool:
    """Serialize one operation against the pause; true only while the session is active.

    A session whose calibration admission is ``pending`` or ``rejected`` never passes.

    Call it after the operation's own record is marked as reserved: an operation that passes
    is ordered before any later pause, and its reservation is visible to the resume checks.
    """
    return session_repo.pass_gate(
        project_id,
        session_id,
        expect={"status": AgentSessionStatus.ACTIVE.value, **ADMITTED_FILTER},
        at=now(),
    )


def in_flight_blockers(project_id: str, session_id: str) -> list[str]:
    """Operations that passed the gate and have not settled, as resume blockers."""
    blockers: list[str] = []
    for operation in in_flight_operations(project_id, session_id):
        kind, operation_id = operation["kind"], operation["id"]
        if kind == "measurement":
            if operation["status"] == "dispatching" and operation["operation_id"] is None:
                blockers.append(
                    f"A measurement is still running (action {operation_id} is being "
                    "dispatched; if its request crashed, QDash cannot tell whether it started, "
                    "so stop the session instead)"
                )
            else:
                blockers.append(
                    f"A measurement is still running (action {operation_id}); wait for it to finish"
                )
        elif kind == "backend_apply":
            blockers.append(f"A backend apply is still in progress (commit {operation_id})")
        else:
            blockers.append(f"A calibration commit is still being saved (commit {operation_id})")
    return blockers
