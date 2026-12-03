"""The hardware reservation and Execution identity an ``ExecutionRuntime`` holds.

An owner adopts the Execution the API scheduled for its flow run (or mints a new
one), reserves the hardware its plan needs under a lock owner that stays the same
for every step of a pipeline, and releases the lock once the run is over. A worker
borrows its owner's reservation scope: it never claims an Execution, takes a lock
or releases one.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.common.execution_resources import merge_resource_scopes, scope_contains
from qdash.workflow.service.execution_id import generate_execution_id

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.common.execution_resources import ExecutionResourceScope
    from qdash.repository import MongoExecutionRepository
    from qdash.repository.protocols import (
        ExecutionCounterRepository,
        ExecutionLockRepository,
    )

logger = logging.getLogger(__name__)


class RuntimeReservation:
    """Execution ID allocation and lock ownership of one runtime.

    ``lock_execution_id`` names the lock owner. It is fixed by the first
    allocation and survives the per-step execution IDs of a pipeline, and
    ``pipeline_active`` keeps the lock held between steps.
    """

    def __init__(
        self,
        *,
        lock_repo: ExecutionLockRepository | None = None,
        counter_repo: ExecutionCounterRepository | None = None,
        execution_repo: MongoExecutionRepository | None = None,
        borrowed_scope: ExecutionResourceScope | None = None,
    ) -> None:
        """Create a reservation; ``borrowed_scope`` is a worker's view of its owner's."""
        self.lock_repo = lock_repo
        self.counter_repo = counter_repo
        self.execution_repo = execution_repo
        self.reserved_scope: ExecutionResourceScope | None = borrowed_scope
        self.lock_acquired = False
        self.lock_execution_id: str | None = None
        self.pipeline_active = False

    def ensure_execution_id(
        self,
        execution_id: str | None,
        *,
        flow_run_id: str | None,
        may_claim: bool,
        project_id: str,
        chip_id: str,
        username: str,
    ) -> str:
        """Adopt the API reservation or mint a history ID, retaining the lock owner.

        ``execution_id`` is the runtime's current one; it is returned unchanged
        when set. ``may_claim`` is false for workers, which always arrive with
        their owner's execution ID and never claim a scheduled one.
        """
        claimed_execution_id: str | None = None
        supplied_execution_id = execution_id is not None
        if execution_id is None:
            # Owners adopt the API's pre-created execution: minting another ID
            # would collide with the lock the API pre-acquired for it.
            if flow_run_id is not None and may_claim:
                if self.execution_repo is None:
                    from qdash.repository import MongoExecutionRepository

                    self.execution_repo = MongoExecutionRepository()
                claimed_execution_id = self.execution_repo.claim_scheduled_execution(
                    project_id=project_id, flow_run_id=flow_run_id
                )
                if claimed_execution_id is not None:
                    logger.info(
                        "Adopted pre-created execution_id=%s for flow_run_id=%s",
                        claimed_execution_id,
                        flow_run_id,
                    )

            execution_id = claimed_execution_id or generate_execution_id(
                username,
                chip_id,
                project_id=project_id,
                counter_repo=self.counter_repo,
            )

        if self.lock_execution_id is None:
            self.lock_execution_id = (
                f"flow:{flow_run_id}"
                if self.pipeline_active
                and flow_run_id is not None
                and flow_run_id != ""
                and claimed_execution_id is None
                and not supplied_execution_id
                else execution_id
            )
        return execution_id

    def acquire(self, scope: ExecutionResourceScope, *, project_id: str) -> None:
        """Atomically reserve ``scope``, never dropping already held resources.

        The lock owner must already be allocated by :meth:`ensure_execution_id`.

        Raises:
            RuntimeError: Another execution holds conflicting resources.
        """
        if self.lock_repo is None:
            from qdash.repository import MongoExecutionLockRepository

            self.lock_repo = MongoExecutionLockRepository()
        if self.reserved_scope is not None:
            scope = merge_resource_scopes(self.reserved_scope, scope)
        if not self.lock_repo.try_lock(
            project_id=project_id,
            execution_id=self.lock_execution_id,
            chip_id=scope.chip_id,
            resources=scope.resources,
            exclusive=scope.exclusive,
        ):
            raise RuntimeError("Calibration is already running. Cannot start a new session.")
        self.reserved_scope = scope
        self.lock_acquired = True

    def validate(
        self,
        parameters: dict[str, Any],
        scope_of: Callable[[dict[str, Any]], ExecutionResourceScope],
    ) -> None:
        """Reject operations beyond the reservation, including those of borrowing workers.

        Raises:
            RuntimeError: ``parameters`` address hardware outside the reservation.
        """
        if self.reserved_scope is None:
            return
        if parameters.get("qids") == []:
            return
        if not scope_contains(self.reserved_scope, scope_of(parameters)):
            raise RuntimeError("Requested hardware is outside the workflow's reserved resources")

    def release_if_acquired(self, *, project_id: str) -> None:
        """Release the lock this runtime took, unless a pipeline still needs it."""
        if self.pipeline_active:
            return
        if self.lock_acquired and self.lock_repo is not None:
            self.lock_repo.unlock(
                project_id=project_id,
                execution_id=self.lock_execution_id,
            )
            self.lock_acquired = False
            self.lock_execution_id = None
