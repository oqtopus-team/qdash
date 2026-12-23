"""Calibration session lookups and the reservations a child is started under.

A child (a pipeline run or an agent session) is started in a calibration session in three
steps: a reservation pushed into the open session together with its count, the child's own
record carrying the reservation, and the removal of the reservation by the same request
(``finalize_calibration_child``). The removal is the child's admission. A pipeline-run
reservation still pending after ``RESERVATION_STALE_AFTER`` belongs to a request that
stopped before launching, so it is removed and its run recorded as rejected
(``recover_stale_pipeline_reservations``).

These primitives depend only on the repositories, so the agent session lifecycle, the
calibration session lifecycle, and ``CalibrationSessionService`` all build on them.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import HTTPException, status

from qdash.api.services.calibration_session.agent_execution_links import utc
from qdash.api.services.run_ledger.dispatch_state import DISPATCH_STALE_AFTER
from qdash.common.utils.datetime import now
from qdash.datamodel.calibration_session import (
    CalibrationChildKind,
    CalibrationChildReservation,
)
from qdash.repository import calibration_session_children as session_children
from qdash.repository.calibration_session import (
    CalibrationSessionRecord,
    MongoCalibrationSessionRepository,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("uvicorn.app")

# A reservation older than this whose child was never recorded belongs to a request that
# stopped (or hangs) between counting the child and writing it.
RESERVATION_STALE_AFTER = DISPATCH_STALE_AFTER
_SESSIONS = MongoCalibrationSessionRepository()


def calibration_session_closed(calibration_session_id: str) -> HTTPException:
    """The refusal of a child whose calibration session is closed."""
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Calibration session {calibration_session_id} is closed; start a new one",
    )


def load_calibration_session(
    project_id: str, calibration_session_id: str
) -> CalibrationSessionRecord:
    """The session in the project, or 404."""
    doc = _SESSIONS.find(project_id, calibration_session_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Calibration session '{calibration_session_id}' not found",
        )
    return doc


def load_owned_calibration_session(
    project_id: str, calibration_session_id: str, username: str
) -> CalibrationSessionRecord:
    """The session in the project, created by ``username``; 404 or 403 otherwise."""
    doc = load_calibration_session(project_id, calibration_session_id)
    if doc.created_by != username:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Calibration session {calibration_session_id} was created by "
                f"{doc.created_by}; only they can start or close work in it"
            ),
        )
    return doc


def reservation_is_stale(reservation: CalibrationChildReservation) -> bool:
    """Whether a reservation is old enough that its request is taken to have stopped."""
    reserved = utc(reservation.reserved_at)
    return reserved is not None and now() - reserved > RESERVATION_STALE_AFTER


def reserve_calibration_child(
    *,
    project_id: str,
    calibration_session_id: str,
    chip_id: str,
    username: str,
    kind: CalibrationChildKind,
    child_id: str,
) -> CalibrationChildReservation:
    """Check that a child may start in the session, and reserve it before it is written.

    The session must be in this project, open, on the child's chip, and created by the
    signed-in user. The reservation is pushed, and the count raised, on the condition that
    the session is still open, so a session closed meanwhile refuses the child and a close
    that follows sees it. The caller writes the child with ``child_id``, then calls
    ``finalize_calibration_child``; on a failure known to have written nothing,
    ``release_calibration_child``.
    """
    doc = load_owned_calibration_session(project_id, calibration_session_id, username)
    if doc.chip_id != chip_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Calibration session {calibration_session_id} is on chip {doc.chip_id}, "
                f"not {chip_id}"
            ),
        )
    reservation = CalibrationChildReservation(
        reservation_id=f"csr-{uuid4()}",
        kind=kind,
        child_id=child_id,
        reserved_by=username,
        reserved_at=now(),
    )
    if not _SESSIONS.reserve_child(project_id, calibration_session_id, reservation):
        raise calibration_session_closed(calibration_session_id)
    return reservation


def finalize_calibration_child(
    *,
    project_id: str,
    calibration_session_id: str,
    reservation_id: str,
    admit: bool = False,
) -> bool:
    """Remove a reservation whose child is now recorded; False when a close cleared it.

    A False answer means the session was closed (or the reservation recovered as never
    started) before the child was recorded: the caller must undo the child, not start it.
    With ``admit`` (an agent session), the same update lists the reservation in
    ``admitted_reservation_ids``: the durable proof the agent session's admission is read
    from, so a crash before the agent session records it loses nothing.
    """
    return _SESSIONS.remove_reservation(
        project_id, calibration_session_id, reservation_id, admit=admit, at=now()
    )


def release_calibration_child(
    *,
    project_id: str,
    calibration_session_id: str,
    reservation_id: str,
    finalize: Callable[..., bool] = finalize_calibration_child,
) -> None:
    """Remove the reservation of a child known not to have been written or started.

    ``finalize`` removes the reservation; ``CalibrationSessionService`` passes its own.
    """
    try:
        finalize(
            project_id=project_id,
            calibration_session_id=calibration_session_id,
            reservation_id=reservation_id,
        )
    except Exception:
        # It stays pending: a close refuses it while recent and reports it after.
        logger.exception(
            "Failed to release reservation %s of calibration session %s",
            reservation_id,
            calibration_session_id,
        )


def reject_unlaunched_run(reservation: CalibrationChildReservation) -> None:
    """Mark the run of a pipeline reservation that never launched as rejected.

    Matches only the attempt that holds this reservation and is still ``dispatching``, so a
    run another attempt holds, or one already settled, is left alone.
    """
    if reservation.kind != CalibrationChildKind.PIPELINE_RUN:
        return
    try:
        session_children.reject_unlaunched_run(
            reservation.child_id,
            reservation.reservation_id,
            error="The run was not launched: its request stopped, or the "
            "calibration session was closed, before the launch",
            at=now(),
        )
    except Exception:
        # It stays dispatching, which a read reports as unknown once stale.
        logger.exception("Failed to record pipeline run %s as not launched", reservation.child_id)


def recover_stale_pipeline_reservations(
    doc: CalibrationSessionRecord,
    *,
    finalize: Callable[..., bool] = finalize_calibration_child,
) -> CalibrationSessionRecord:
    """Reject pipeline runs whose request stopped before launching them; the session after.

    A pipeline run is launched only by the request that removed its reservation, so a
    reservation still pending long after it was made belongs to a launch that never
    happened. Removing it first makes that request, if it is only slow, find it gone and
    refuse to launch. ``finalize`` removes each reservation; ``CalibrationSessionService``
    passes its own.
    """
    stale = [
        reservation
        for reservation in doc.pending_children
        if reservation.kind == CalibrationChildKind.PIPELINE_RUN
        and reservation_is_stale(reservation)
    ]
    if not stale:
        return doc
    for reservation in stale:
        removed = finalize(
            project_id=doc.project_id,
            calibration_session_id=doc.calibration_session_id,
            reservation_id=reservation.reservation_id,
        )
        if removed:
            reject_unlaunched_run(reservation)
    return load_calibration_session(doc.project_id, doc.calibration_session_id)


def recover_calibration_reservations(project_id: str, calibration_session_id: str) -> None:
    """Reject runs whose request stopped before launching them; nothing if none is found."""
    doc = _SESSIONS.find(project_id, calibration_session_id)
    if doc is not None:
        recover_stale_pipeline_reservations(doc)
