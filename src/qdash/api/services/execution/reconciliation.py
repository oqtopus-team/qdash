"""Reconcile open executions and execution lock claims against Prefect.

A run whose worker died without running its closing hooks leaves its execution open and its
lock claims held. These helpers read the flow run states from Prefect, close the executions
of ended runs, and release claims whose owner ended or was never recorded.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from uuid import UUID

from qdash.api.services.execution_reconciliation import (
    MISSING_FLOW_RUN_GRACE_SECONDS,
    OPEN_EXECUTION_STATUSES,
    ORPHAN_LOCK_GRACE_SECONDS,
    PREFECT_TERMINAL_STATES,
    ReconcileOutcome,
    close_reconciled_docs,
    extract_error_summary,
    is_uuid,
    older_than,
    reconcile_outcome,
)
from qdash.common.execution_resources import (
    MIGRATION_EXECUTION_LOCK_PREFIX,
    MIGRATION_LOCK_LEASE,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionStatusModel

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.api.services.orchestration import FlowRunController
    from qdash.repository.execution_history import (
        ExecutionHistoryRecord,
        MongoExecutionHistoryRepository,
    )
    from qdash.repository.execution_lock import LockClaimInfo, MongoExecutionLockRepository

logger = logging.getLogger(__name__)

RECONCILE_TIMEOUT_SECONDS = 5.0
# How often a lock-status poll checks Prefect for running owners and calibration run reservations.
# The UI polls every few seconds per client; scheduled and cancelling owners are checked on
# every poll, and conflicts and the lifecycle sweep reconcile everything unthrottled.
RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS = 30.0
_RECONCILED_ON_EVERY_POLL = (ExecutionStatusModel.SCHEDULED, ExecutionStatusModel.CANCELLING)
# Flow run states whose Prefect error logs explain why the execution is being failed.
_STATES_WITH_ERROR_LOGS = frozenset({"CRASHED", "FAILED"})


def read_flow_run_states(
    flow_run_ids: list[str], flow_runs: FlowRunController | None = None
) -> dict[str, str | None]:
    """The Prefect state type of each flow run, in one request.

    A run Prefect does not report is absent; one it reports without a state maps to None.
    Raises when Prefect cannot be read.
    """
    from qdash.api.adapters.prefect.defaults import default_flow_run_controller

    controller = flow_runs or default_flow_run_controller()
    return controller.read_flow_run_states(flow_run_ids, timeout=RECONCILE_TIMEOUT_SECONDS)


def reconcile_with_prefect(
    executions: list[ExecutionHistoryRecord], flow_runs: FlowRunController | None = None
) -> None:
    """Close executions whose Prefect flow run has already finished.

    When the Prefect runner dies before an execution's own closing hooks run, the execution
    can be left ``running`` or ``scheduled`` in Mongo forever (issue #1111). This
    cross-checks any still-open execution against Prefect and finalizes it if the underlying
    flow run has already reached a terminal state, patching the passed-in documents in place
    so callers see the reconciled state without a second database round trip.

    Only open documents whose note contains a valid ``flow_run_id`` are considered; others
    are left untouched. Failures are logged, never raised.
    """
    try:
        targets: dict[str, list[ExecutionHistoryRecord]] = {}
        for doc in executions:
            if doc.status not in OPEN_EXECUTION_STATUSES:
                continue
            flow_run_id = (doc.note or {}).get("flow_run_id")
            if not flow_run_id or not isinstance(flow_run_id, str):
                continue
            try:
                UUID(flow_run_id)
            except ValueError:
                continue
            targets.setdefault(flow_run_id, []).append(doc)

        if not targets:
            return

        from qdash.api.adapters.prefect.defaults import default_flow_run_controller

        controller = flow_runs or default_flow_run_controller()
        run_states = read_flow_run_states(list(targets), controller)
        current = now()

        for flow_run_id, docs in targets.items():
            project_id = docs[0].project_id
            if project_id is None or project_id == "":
                continue

            state = run_states.get(flow_run_id)
            reported = flow_run_id in run_states

            by_outcome: dict[ReconcileOutcome, list[ExecutionHistoryRecord]] = {}
            for doc in docs:
                outcome = reconcile_outcome(
                    state,
                    doc.status,
                    flow_run_missing=not reported
                    and older_than(doc.start_at, MISSING_FLOW_RUN_GRACE_SECONDS, current),
                )
                if outcome is not None:
                    by_outcome.setdefault(outcome, []).append(doc)

            if by_outcome and state in _STATES_WITH_ERROR_LOGS:
                summary = _read_error_summary(controller, flow_run_id)
                if summary is not None:
                    by_outcome = {
                        outcome._replace(message=f"{outcome.message}: {summary}"): outcome_docs
                        for outcome, outcome_docs in by_outcome.items()
                    }

            for outcome, outcome_docs in by_outcome.items():
                close_reconciled_docs(
                    project_id=project_id,
                    flow_run_id=flow_run_id,
                    docs=outcome_docs,
                    outcome=outcome,
                )
    except Exception:
        logger.warning("Prefect reconciliation failed", exc_info=True)


def _read_error_summary(controller: FlowRunController, flow_run_id: str) -> str | None:
    """A summary of a flow run's Prefect error logs, or None when none can be read.

    A crash before the flow body runs (an import error, for example) leaves its cause only in
    Prefect's logs. Reading them is best effort: a failure never keeps the execution open.
    """
    try:
        messages = controller.read_flow_run_error_logs(
            flow_run_id, timeout=RECONCILE_TIMEOUT_SECONDS
        )
    except Exception:
        logger.warning(
            "Could not read the Prefect error logs of flow run %s", flow_run_id, exc_info=True
        )
        return None
    return extract_error_summary(messages)


class LockReconciler:
    """Releases a project's lock claims whose runs have already ended or never started."""

    def __init__(
        self,
        history_repo: MongoExecutionHistoryRepository,
        lock_repo: MongoExecutionLockRepository,
        flow_runs: FlowRunController | None = None,
    ) -> None:
        self._history_repo = history_repo
        self._lock_repo = lock_repo
        self._flow_runs = flow_runs

    def reconcile(
        self, project_id: str, *, include_running: bool = True
    ) -> ExecutionHistoryRecord | None:
        """Reconcile a project's lock claims; return its latest execution, as reconciled.

        Without ``include_running`` only scheduled and cancelling owners and unrecorded
        claims are reconciled, which skips the Prefect reads of long-running work.
        """
        latest = self._history_repo.find_latest_by_project(project_id)
        candidates = {latest.execution_id: latest} if latest is not None else {}
        unrecorded: list[LockClaimInfo] = []
        unrecorded_flows: dict[str, LockClaimInfo] = {}
        migration_claims: list[LockClaimInfo] = []
        for claim in self._lock_repo.list_claims(project_id):
            owner_id = claim.execution_id
            if owner_id in candidates:
                continue
            if owner_id.startswith(MIGRATION_EXECUTION_LOCK_PREFIX):
                # A database migration records no execution; it holds its claim for a lease.
                migration_claims.append(claim)
                continue
            if owner_id.startswith("flow:"):
                owners = self._history_repo.list_by_flow_run_id(project_id, owner_id[5:])
                if not owners:
                    unrecorded_flows[owner_id[5:]] = claim
            else:
                owner = self._history_repo.find_by_id(project_id, owner_id)
                owners = [owner] if owner is not None else []
                if not owners:
                    unrecorded.append(claim)
            candidates.update({owner.execution_id: owner for owner in owners})
        reconciled = OPEN_EXECUTION_STATUSES if include_running else _RECONCILED_ON_EVERY_POLL
        targets = [doc for doc in candidates.values() if doc.status in reconciled]
        if targets:
            reconcile_with_prefect(targets, self._flow_runs)

        current = now()
        for claim in unrecorded:
            if not older_than(claim.claimed_at, ORPHAN_LOCK_GRACE_SECONDS, current):
                continue
            # Re-read: a run recorded since the scan above owns its claim again.
            if self._history_repo.find_by_id(project_id, claim.execution_id) is not None:
                continue
            logger.warning(
                "Releasing the execution lock claim of %s in project %s: no execution was "
                "recorded for it within %.0f seconds",
                claim.execution_id,
                project_id,
                ORPHAN_LOCK_GRACE_SECONDS,
            )
            self._lock_repo.unlock(project_id, claim.execution_id)
        for claim in migration_claims:
            if not older_than(claim.claimed_at, MIGRATION_LOCK_LEASE.total_seconds(), current):
                continue
            # The migration renews its lease while it runs: release only if the claim is
            # still expired at the moment of release, not merely in the snapshot read above.
            expired_before = current - MIGRATION_LOCK_LEASE
            if self._lock_repo.unlock_if_expired(project_id, claim.execution_id, expired_before):
                logger.warning(
                    "Released the execution lock claim of migration %s in project %s: it "
                    "outlived its %.0f second lease",
                    claim.execution_id,
                    project_id,
                    MIGRATION_LOCK_LEASE.total_seconds(),
                )
        if unrecorded_flows and include_running:
            self._release_ended_flow_claims(project_id, unrecorded_flows, current)
        return latest

    def _release_ended_flow_claims(
        self, project_id: str, claims: dict[str, LockClaimInfo], current: datetime
    ) -> None:
        """Release ``flow:<flow_run_id>`` claims whose flow run ended before recording a step.

        Prefect being unreadable keeps every claim.
        """
        flow_run_ids = [flow_run_id for flow_run_id in claims if is_uuid(flow_run_id)]
        if not flow_run_ids:
            return
        try:
            states = read_flow_run_states(flow_run_ids, self._flow_runs)
        except Exception:
            logger.warning("Prefect reconciliation of flow lock claims failed", exc_info=True)
            return
        for flow_run_id in flow_run_ids:
            claim = claims[flow_run_id]
            if flow_run_id in states:
                state = states[flow_run_id]
                if state not in PREFECT_TERMINAL_STATES:
                    continue
                reason = f"its flow run is {str(state).lower()}"
            elif older_than(claim.claimed_at, MISSING_FLOW_RUN_GRACE_SECONDS, current):
                reason = "Prefect does not report its flow run"
            else:
                continue
            if self._history_repo.list_by_flow_run_id(project_id, flow_run_id):
                continue
            logger.warning(
                "Releasing the execution lock claim %s in project %s: %s",
                claim.execution_id,
                project_id,
                reason,
            )
            self._lock_repo.unlock(project_id, claim.execution_id)
