"""Execution lock coordination and Prefect flow-run dispatch."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.errors import ConflictError, ExternalDependencyError, NotFoundError
from qdash.common.config.path_resolver import execution_calib_data_dir
from qdash.common.execution_resources import (
    ExecutionResourceScope,
    resolve_execution_resource_scope,
    resolve_workflow_resource_scope,
)
from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.common.utils.datetime import now
from qdash.config import get_settings
from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.repository import MongoExecutionRepository
from qdash.repository.chip_mux_mapping import resolve_chip_mux_mapping
from qdash.repository.execution_id import generate_execution_id

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from uuid import UUID

    from qdash.api.services.flow.types import CalibrationRunNote, FlowRunContext
    from qdash.api.services.orchestration import FlowDispatcher, SystemDeployment
    from qdash.repository import MongoExecutionLockRepository, MongoProjectRepository

logger = logging.getLogger("uvicorn.app")

EXECUTION_IN_PROGRESS_DETAIL = (
    "Another calibration execution is using overlapping hardware resources"
)

_WHOLE_CHIP_REASON = (
    "This workflow requires the entire chip for its steps. "
    "Another calibration is using this chip; wait for it to finish."
)
_SCOPED_CONFLICT_REASON = (
    "Another calibration is using hardware required by this run. "
    "Wait for it to finish or select different targets."
)


class FlowDispatchError(RuntimeError):
    """Raised when Prefect cannot create a flow run for a dispatched execution."""


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Prefect and QDash identifiers for a dispatched run."""

    flow_run_id: str
    flow_run_url: str
    execution_id: str | None
    qdash_ui_url: str


class ExecutionCoordinator:
    """Claim the execution lock, dispatch the run and record it before it starts."""

    def __init__(
        self,
        *,
        lock_repository: MongoExecutionLockRepository | None = None,
        execution_repository: MongoExecutionRepository | None = None,
        prefect: FlowDispatcher | None = None,
        id_factory: Callable[..., str] = generate_execution_id,
        reconcile_locks: Callable[[str], None] | None = None,
        project_repository: MongoProjectRepository | None = None,
    ) -> None:
        """Wire the lock and execution stores.

        ``reconcile_locks`` releases a project's stale claims; it runs only after a conflict,
        so a claim left by a run that already ended does not refuse a launch until a later
        lock-status read or sweep would have released it.

        With ``project_repository``, a run is dispatched only while its project exists: a
        claim is released when the project is gone, and a run that claims nothing is refused.
        """
        self._locks = lock_repository
        self._executions = execution_repository
        from qdash.api.adapters.prefect.defaults import default_flow_dispatcher

        self._prefect = prefect or default_flow_dispatcher()
        self._new_execution_id = id_factory
        self._reconcile_locks = reconcile_locks
        self._projects = project_repository

    def availability(
        self,
        *,
        project_id: str,
        chip_id: str,
        parameters: Mapping[str, Any],
        workflow: bool,
    ) -> tuple[bool, str | None]:
        """Report whether the hardware a run needs is free, without claiming it."""
        if self._locks is None:
            raise ExternalDependencyError("Execution availability is unavailable")

        scope = _resource_scope(project_id, chip_id, parameters, workflow=workflow)
        if self._locks.has_conflict(project_id, scope):
            return False, _WHOLE_CHIP_REASON if workflow else _SCOPED_CONFLICT_REASON
        return True, None

    def ensure_available(
        self,
        *,
        project_id: str,
        chip_id: str,
        parameters: Mapping[str, Any],
        workflow: bool,
    ) -> None:
        """Refuse a run whose hardware an existing claim already holds, claiming nothing.

        A launch checks this before it records its run, so a request the lock would refuse
        leaves no run, session or execution behind. It answers the same 409 as the claim at
        dispatch and skips exactly where the claim does (no lock repository, no chip). It is
        only a preflight: a claim made between this check and the dispatch still makes the
        claim itself refuse the run, before any flow run is created.
        """
        if self._locks is None or not chip_id:
            return
        scope = _resource_scope(project_id, chip_id, parameters, workflow=workflow)
        if self._locks.has_conflict(project_id, scope) and (
            not self._reconciled(project_id) or self._locks.has_conflict(project_id, scope)
        ):
            raise ConflictError(EXECUTION_IN_PROGRESS_DETAIL)

    async def dispatch_run(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str,
        name: str,
        deployment_id: UUID | str,
        parameters: Mapping[str, Any],
        tags: list[str] | None = None,
        workflow: bool = False,
        context: FlowRunContext | None = None,
        note: CalibrationRunNote | None = None,
    ) -> DispatchResult:
        """Dispatch a run that owns the execution lock until the flow adopts it."""
        claimed_execution_id = self._claim(
            project_id=project_id,
            username=username,
            chip_id=chip_id,
            parameters=parameters,
            workflow=workflow,
        )

        try:
            flow_run_id = await self._prefect.create_flow_run(
                deployment_id=deployment_id,
                parameters=parameters,
                context=context,
            )
        except Exception as exc:
            # Nothing reached Prefect, so the flow will never adopt the lock.
            self._release(project_id, claimed_execution_id)
            raise FlowDispatchError(str(exc)) from exc

        execution_id = self._create_scheduled_execution(
            project_id=project_id,
            username=username,
            chip_id=chip_id,
            name=name,
            flow_run_id=flow_run_id,
            execution_id=claimed_execution_id,
            tags=tags,
            note=note,
        )
        if execution_id is None:
            self._release(project_id, claimed_execution_id)

        settings = get_settings()
        return DispatchResult(
            flow_run_id=flow_run_id,
            flow_run_url=_flow_run_url(settings.prefect_public_url, flow_run_id),
            execution_id=execution_id,
            qdash_ui_url=_qdash_ui_url(settings.public_url, chip_id, execution_id),
        )

    async def dispatch_background(
        self,
        *,
        deployment_id: UUID | str,
        parameters: Mapping[str, Any],
        idempotency_key: str | None = None,
    ) -> str:
        """Dispatch a run that owns no execution lock and records no execution row."""
        try:
            flow_run_id = await self._prefect.create_flow_run(
                deployment_id=deployment_id,
                parameters=parameters,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise FlowDispatchError(str(exc)) from exc

        return flow_run_id

    async def read_deployment_id(self, deployment_name: str) -> UUID:
        """Resolve the deployment ID of a system deployment."""
        return await self._prefect.read_deployment_id(deployment_name)

    async def read_deployment(self, deployment_name: str) -> SystemDeployment:
        """Resolve a system deployment with the parameter schema it was registered with."""
        return await self._prefect.read_deployment(deployment_name)

    async def delete_deployment(self, deployment_id: str) -> None:
        """Drop the Prefect deployment of a flow that is being deleted."""
        await self._prefect.delete_deployment(deployment_id)

    async def pause_deployment_schedules(self, deployment_id: str) -> int:
        """Pause the active cron schedules of a flow being archived; return how many."""
        return await self._prefect.pause_deployment_schedules(deployment_id)

    def _claim(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str,
        parameters: Mapping[str, Any],
        workflow: bool,
    ) -> str | None:
        """Claim the project execution lock for a run about to be dispatched.

        The claim is atomic, so concurrent requests are serialized before any
        Prefect flow run is created. It is skipped when no ``chip_id`` can be
        resolved, since there is then no execution ID to own the lock; such a
        run falls back to the flow taking the lock itself, as cron schedules
        do.
        """
        if self._locks is None or not chip_id:
            self._ensure_project_exists(project_id, None)
            return None

        execution_id = self._new_execution_id(username, chip_id, project_id=project_id)
        scope = _resource_scope(project_id, chip_id, parameters, workflow=workflow)
        locks = self._locks

        def claim() -> bool:
            return locks.try_lock(
                project_id=project_id,
                execution_id=execution_id,
                chip_id=scope.chip_id,
                resources=scope.resources,
                exclusive=scope.exclusive,
            )

        if not claim() and (not self._reconciled(project_id) or not claim()):
            raise ConflictError(EXECUTION_IN_PROGRESS_DETAIL)
        # A deletion keeps the project's lock, but a stale-claim sweep may release it; a
        # request authorized before the deletion must still not start a run of a project
        # that no longer exists.
        self._ensure_project_exists(project_id, execution_id)
        return execution_id

    def _ensure_project_exists(self, project_id: str, claimed: str | None) -> None:
        """Refuse a run of a deleted project, releasing the claim made for it, if any.

        The claim is released also when the lookup itself fails, so an unreachable store
        never leaves the project locked by a run that was not dispatched.
        """
        if self._projects is None:
            return
        try:
            found = self._projects.find_by_id(project_id) is not None
        except Exception:
            self._release(project_id, claimed)
            raise
        if not found:
            self._release(project_id, claimed)
            raise NotFoundError(f"Project '{project_id}' not found")

    def _reconciled(self, project_id: str) -> bool:
        """Try to release the project's stale claims after a conflict; False when not wired.

        A reconciliation failure is logged, not raised: it may have released some claims
        before failing, so the caller still checks again and answers the conflict it finds.
        """
        if self._reconcile_locks is None:
            return False
        try:
            self._reconcile_locks(project_id)
        except Exception:
            logger.warning(
                "Reconciling execution locks for project %s failed", project_id, exc_info=True
            )
        return True

    def _release(self, project_id: str, execution_id: str | None) -> None:
        """Release a lock claimed for a run that never reached the flow process.

        Once the ``scheduled`` execution exists, the lock is released by
        whoever closes it, so this only covers dispatch failures in between.
        Releasing is best effort: a failure here is logged rather than raised
        over the original error.
        """
        if execution_id is None or self._locks is None:
            return
        try:
            self._locks.unlock(project_id=project_id, execution_id=execution_id)
        except Exception:
            logger.warning(
                "Failed to release the execution lock claimed for execution_id=%s",
                execution_id,
                exc_info=True,
            )

    def _create_scheduled_execution(
        self,
        *,
        project_id: str,
        username: str,
        chip_id: str | None,
        name: str,
        flow_run_id: str,
        execution_id: str | None = None,
        tags: list[str] | None = None,
        note: CalibrationRunNote | None = None,
    ) -> str | None:
        """Pre-create a scheduled execution row for a freshly created flow run.

        This makes the run visible in execution history immediately, before the
        flow process itself has had a chance to create its own execution record,
        so that a run which fails or is orphaned before reaching that point can
        still be found and closed (by the flow's own hooks or by reconciliation).

        Pre-creation is deliberately best effort: the Prefect flow run has
        already been created by the time this runs, and a bookkeeping failure
        here is not a reason to cancel a healthy calibration. On failure the
        run is left going and the worker's calibration session allocates an
        execution ID of its own at flow start, exactly as it does for runs that
        never went through the API (cron schedules). Callers fall back to the
        flow run ID for the response, so the only thing lost is the
        ``scheduled`` row that would have been visible before the flow started.
        """
        if chip_id is None or chip_id == "":
            logger.warning(
                "Skipping scheduled execution pre-creation for flow run %s: no chip_id could be resolved",
                flow_run_id,
            )
            return None

        try:
            if execution_id is None:
                execution_id = self._new_execution_id(username, chip_id, project_id=project_id)
            calib_data_path = str(execution_calib_data_dir(username, execution_id))

            model = ExecutionModel(
                project_id=project_id,
                username=username,
                name=name,
                execution_id=execution_id,
                calib_data_path=calib_data_path,
                # ``note`` names the run's calibration session and run, as the worker will.
                note={**(note or {}), "flow_run_id": flow_run_id},
                status=ExecutionStatusModel.SCHEDULED,
                tags=tags or [],
                chip_id=chip_id,
                start_at=now(),
                end_at=None,
                elapsed_time=None,
                message="",
                system_info=SystemInfoModel(),
            )
            (self._executions or MongoExecutionRepository()).save(model)
        except Exception:
            logger.warning(
                "Failed to pre-create scheduled execution for flow_run_id=%s",
                flow_run_id,
                exc_info=True,
            )
            return None
        return execution_id


def _resource_scope(
    project_id: str, chip_id: str, parameters: Mapping[str, Any], *, workflow: bool
) -> ExecutionResourceScope:
    """The hardware a run claims: the whole chip for a workflow, else its targets' scope.

    The wiring comes from the configuration tree of the run's ``backend_name`` parameter,
    or of the default backend when the run names none.
    """
    if workflow:
        return resolve_workflow_resource_scope(chip_id)
    normalized_chip_id = chip_id.strip()
    try:
        # The project scopes the chip lookup that yields its topology's MUX mapping.
        mux_mapping = (
            resolve_chip_mux_mapping(project_id, normalized_chip_id)
            if project_id != "" and normalized_chip_id != ""
            else MuxMapping.legacy()
        )
    except MuxMappingError:
        return ExecutionResourceScope(chip_id=normalized_chip_id, exclusive=True)
    return resolve_execution_resource_scope(
        chip_id,
        parameters,
        wiring_path=get_backend_manifest(_run_backend(parameters)).wiring_path(normalized_chip_id),
        mux_mapping=mux_mapping,
    )


def _run_backend(parameters: Mapping[str, Any]) -> str | None:
    """The backend a run's parameters name, or None for the default backend."""
    backend = parameters.get("backend_name")
    return backend if isinstance(backend, str) and backend else None


def _flow_run_url(prefect_public_url: str, flow_run_id: str) -> str:
    """Build the Prefect UI URL of a flow run (see ``Settings.prefect_public_url``)."""
    return f"{prefect_public_url}/runs/flow-run/{flow_run_id}"


def _qdash_ui_url(public_url: str, chip_id: str | None, execution_id: str | None) -> str:
    """Build the QDash UI URL of an execution."""
    base = f"{public_url}/execution"
    if chip_id is None or chip_id == "":
        return base
    if execution_id is None or execution_id == "":
        return f"{base}/{chip_id}"
    return f"{base}/{chip_id}/{execution_id}"
