"""Settle agent candidate backend applies whose flow run died without settling them.

A worker that is OOM-killed or SIGKILLed is reported crashed by Prefect without running the
flow's hooks, and a dispatch that timed out may never record its flow run. Either leaves the
commit ``dispatching``, ``queued`` or ``applying`` and the chip's apply lease held, which
blocks every later apply on the chip. The lifecycle sweep calls
``reconcile_unsettled_applies`` to fail such an apply and release its lease once:

- Prefect reports its flow run ended (a run that completed without settling the commit is
  failed as well), or does not report it ``MISSING_FLOW_RUN_GRACE_SECONDS`` after the
  request; or
- it is still ``dispatching`` with no recorded flow run ``ORPHAN_LOCK_GRACE_SECONDS`` after
  the request, well past the dispatch deadline.

A lease whose apply already settled (its release was interrupted) is released as well.

Each change is fenced by the attempt's dispatch token and the status that was read, so an
apply that settled or moved on meanwhile, or a newer retry, is never touched. A run that
starts after its attempt was failed is refused by the same fence and writes nothing.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import HTTPException

from qdash.api.lib.errors import AppError
from qdash.api.services.execution_reconciliation import (
    MISSING_FLOW_RUN_GRACE_SECONDS,
    ORPHAN_LOCK_GRACE_SECONDS,
    PREFECT_TERMINAL_STATES,
    is_uuid,
    older_than,
)
from qdash.common.utils.datetime import now
from qdash.repository.agent_candidate_commit import MongoAgentCandidateCommitRepository
from qdash.repository.agent_parameter_state import (
    LEASE_HOLDING_BACKEND_STATUSES,
    list_apply_leases,
    release_backend_apply_lock,
)
from qdash.repository.agent_session import MongoAgentSessionRepository

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from qdash.repository.agent_candidate_commit import UnsettledApply

logger = logging.getLogger(__name__)

UNSETTLED_APPLY_STATUSES = ("dispatching", "queued", "applying")
# Unsettled applies one sweep reads, oldest request first.
APPLY_SWEEP_BATCH = 200


def reconcile_unsettled_applies(
    read_flow_states: Callable[[Sequence[str]], Mapping[str, str | None]],
    *,
    stop: threading.Event | None = None,
    at: datetime | None = None,
) -> list[str]:
    """Fail the unsettled applies whose flow run ended or never started; return their IDs.

    Prefect is read once for the batch; when it cannot be read, applies with a recorded
    flow run are left as they are.
    """
    current = at or now()
    docs = MongoAgentCandidateCommitRepository().list_unsettled_applies(
        statuses=UNSETTLED_APPLY_STATUSES, limit=APPLY_SWEEP_BATCH
    )
    flow_run_ids = sorted({op for doc in docs if (op := _operation_id(doc)) is not None})
    states: Mapping[str, str | None] | None = dict[str, str | None]()
    if flow_run_ids:
        try:
            states = read_flow_states(flow_run_ids)
        except Exception:
            logger.warning("Reading flow run states of agent applies failed", exc_info=True)
            states = None

    failed: list[str] = []
    for doc in docs:
        if stop is not None and stop.is_set():
            break
        reason = _unsettled_reason(doc, states, current)
        if reason is not None and _fail(doc, reason):
            failed.append(doc.commit_id)
    if stop is None or not stop.is_set():
        release_orphaned_leases()
    return failed


def release_orphaned_leases() -> list[str]:
    """Release chip apply leases no unsettled apply holds; return the chips released.

    A settled apply whose own release was interrupted leaves its lease behind. The next
    apply on the chip would replace it anyway, but until then the chip reads as busy. The
    release is a compare-and-delete on the lease's commit and token, so a lease taken again
    meanwhile stays.
    """
    commits = MongoAgentCandidateCommitRepository()
    released: list[str] = []
    for lease in list_apply_leases():
        if commits.holds_lease(
            lease.get("project_id"),
            lease.get("commit_id"),
            lease.get("token"),
            statuses=LEASE_HOLDING_BACKEND_STATUSES,
        ):
            continue
        chip_id = str(lease.get("chip_id"))
        logger.warning(
            "Releasing the apply lease of chip %s left by settled commit %s",
            chip_id,
            lease.get("commit_id"),
        )
        release_backend_apply_lock(chip_id, str(lease.get("commit_id")), lease.get("token"))
        released.append(chip_id)
    return released


def settle_failed_apply_dispatch(
    project_id: str, commit_id: str, token: str, chip_id: str, error: Exception
) -> None:
    """Record a dispatch of an apply that raised, settling it only when nothing was sent.

    A 503 is refused before anything reached Prefect, so the apply fails and the chip's lease
    is released at once. Any other failure (a timeout, a Prefect error) has an unknown
    outcome: Prefect may have accepted the run, whose worker may be writing under the lease,
    so the reservation and lease stay until ``reconcile_unsettled_applies`` sees the flow
    run end or the dispatch grace pass. Only a reservation still ``dispatching`` is changed.
    """
    commits = MongoAgentCandidateCommitRepository()
    if isinstance(error, HTTPException | AppError) and error.status_code == 503:
        commits.set_while_dispatching(
            project_id,
            commit_id,
            token,
            {"backend_status": "failed", "backend_error": str(error)},
        )
        release_backend_apply_lock(chip_id, commit_id, token)
        return
    commits.set_while_dispatching(
        project_id, commit_id, token, {"backend_error": f"Dispatch outcome unknown: {error}"}
    )


def _operation_id(doc: UnsettledApply) -> str | None:
    operation_id = doc.backend_operation_id
    if isinstance(operation_id, str) and is_uuid(operation_id):
        return operation_id
    return None


def _unsettled_reason(
    doc: UnsettledApply, states: Mapping[str, str | None] | None, current: datetime
) -> str | None:
    """Why the apply can no longer settle on its own, or None while it still may."""
    requested_at = doc.backend_requested_at
    flow_run_id = _operation_id(doc)
    if flow_run_id is not None:
        if states is None:
            return None
        if flow_run_id in states:
            state = states[flow_run_id]
            if state not in PREFECT_TERMINAL_STATES:
                return None
            return (
                f"Backend apply flow run {flow_run_id} ended ({str(state).lower()}) "
                "before the apply settled"
            )
        if older_than(requested_at, MISSING_FLOW_RUN_GRACE_SECONDS, current):
            return f"Backend apply flow run {flow_run_id} is not reported by Prefect"
        return None
    if doc.backend_status == "dispatching" and older_than(
        requested_at, ORPHAN_LOCK_GRACE_SECONDS, current
    ):
        return "The apply dispatch never confirmed a flow run"
    return None


def _fail(doc: UnsettledApply, reason: str) -> bool:
    """Fail one apply if it is still as read, then release its chip lease."""
    if not MongoAgentCandidateCommitRepository().fail_unsettled_apply(doc, reason=reason, at=now()):
        return False
    logger.warning("Failed agent candidate apply %s: %s", doc.commit_id, reason)
    chip_id = doc.chip_id or _session_chip(doc.project_id, doc.session_id)
    if chip_id:
        release_backend_apply_lock(str(chip_id), doc.commit_id, doc.backend_dispatch_token)
    return True


def _session_chip(project_id: str, session_id: object) -> str:
    if not isinstance(session_id, str) or session_id == "":
        return ""
    session = MongoAgentSessionRepository().find(project_id, session_id)
    return session.chip_id if session is not None else ""
