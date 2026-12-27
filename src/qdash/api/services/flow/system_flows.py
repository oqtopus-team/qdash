"""Launches of the system flows: single task, calibration run, agent candidate apply.

These deployments are registered by the worker under fixed names, so a launch resolves the
deployment by name and sends the fixed parameters of ``flow.types``. The single-task and
calibration run deployments exist once per work pool: a run resolves the copy on its backend's
pool (``plugins.yaml`` ``work_pool``), which that pool's worker registered at startup.
The agent candidate apply deployment is not backend-bound and stays on the default pool.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.api.lib.errors import ExternalDependencyError, OperationFailedError
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.services.flow.agent_apply import (
    AGENT_CANDIDATE_APPLY_DEPLOYMENT,
    agent_apply_idempotency_key,
    agent_apply_parameters,
)
from qdash.api.services.flow.dispatch import (
    CALIBRATION_RUN_DEPLOYMENT,
    CALIBRATION_RUN_UNAVAILABLE,
    SINGLE_TASK_DEPLOYMENT,
    approved_plan_contract,
    backend_deployment,
    calibration_note_of,
    calibration_run_parameters,
    execute_response,
    first_step_name,
    single_task_context,
    single_task_parameters,
    with_calibration_run,
)
from qdash.api.services.flow.execution import FlowDispatchError
from qdash.api.services.orchestration import SystemDeploymentUnavailable
from qdash.config import get_settings
from qdash.datamodel.calibration_plan import APPROVED_PLAN_CONTRACT

if TYPE_CHECKING:
    from uuid import UUID

    from qdash.api.services.flow.execution import ExecutionCoordinator
    from qdash.api.services.flow.types import ApprovedPlanContract
    from qdash.datamodel.run import RunIdentity

logger = logging.getLogger("uvicorn.app")

# Codes of unexpected system flow dispatch failures; the handler logs the cause under an ID.
FLOW_TASK_DISPATCH_FAILED = "flow_task_dispatch_failed"
CALIBRATION_RUN_DISPATCH_FAILED = "calibration_run_dispatch_failed"
AGENT_APPLY_DISPATCH_FAILED = "agent_apply_dispatch_failed"

_SYSTEM_DEPLOYMENT_UNAVAILABLE = (
    "System deployment not available. The worker may not have started yet."
)


class SystemFlowLauncher:
    """Launch the worker's system deployments through an execution coordinator."""

    def __init__(self, coordinator: ExecutionCoordinator) -> None:
        """Dispatch through ``coordinator``, which owns the execution lock and Prefect."""
        self._coordinator = coordinator

    async def execute_single_task_from_snapshot(
        self,
        *,
        task_name: str,
        qid: str,
        chip_id: str,
        source_execution_id: str | None,
        username: str,
        project_id: str,
        tags: list[str] | None = None,
        source_task_id: str | None = None,
        parameter_overrides: dict[str, dict[str, Any]] | None = None,
        update_params: bool = True,
        update_calibration_parameters: bool = True,
        reconfigure: bool = False,
        execution_name: str | None = None,
        backend_name: str | None = None,
        default_run_parameters: dict[str, Any] | None = None,
        task_run_parameters: dict[str, dict[str, Any]] | None = None,
        calibration_run: RunIdentity | None = None,
        ungrouped: bool = False,
    ) -> ExecuteFlowResponse:
        """Execute one task for one qubit through the system single-task deployment.

        The deployment is looked up by name, so no FlowDocument is involved, and
        the run claims the same execution lock as a full workflow.
        """
        target = backend_deployment(SINGLE_TASK_DEPLOYMENT, backend_name)
        deployment_id = await self._system_deployment(
            target.name,
            unavailable_detail=target.unavailable_detail(_SYSTEM_DEPLOYMENT_UNAVAILABLE),
        )

        flow_name = execution_name or f"re-execute:{task_name}"
        parameters = single_task_parameters(
            username=username,
            chip_id=chip_id,
            qid=qid,
            task_name=task_name,
            source_execution_id=source_execution_id,
            project_id=project_id,
            flow_name=flow_name,
            tags=tags,
            source_task_id=source_task_id,
            parameter_overrides=parameter_overrides,
            update_calibration_parameters=update_calibration_parameters,
            update_params=update_params,
            reconfigure=reconfigure,
            backend_name=backend_name,
            default_run_parameters=default_run_parameters,
            task_run_parameters=task_run_parameters,
        )

        logger.info(
            "Executing single task '%s' for qid=%s (deployment=%s) with parameters: %s",
            task_name,
            qid,
            deployment_id,
            parameters,
        )

        try:
            context = single_task_context(calibration_run, ungrouped=ungrouped)
            result = await self._coordinator.dispatch_run(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                name=flow_name,
                deployment_id=deployment_id,
                parameters=parameters,
                tags=tags,
                note=calibration_note_of(calibration_run),
                context=context or None,
            )
        except FlowDispatchError as exc:
            raise OperationFailedError(
                code=FLOW_TASK_DISPATCH_FAILED,
                message=f"Failed to execute single task '{task_name}'",
            ) from exc

        logger.info("Single-task flow run created: %s", result.flow_run_id)
        return execute_response(
            result,
            f"Single task '{task_name}' (qid={qid}) "
            f"re-execution started from snapshot {source_execution_id}",
            calibration_run,
        )

    async def execute_calibration_spec(
        self,
        *,
        spec: dict[str, Any],
        chip_id: str,
        username: str,
        project_id: str,
        backend_name: str | None = None,
        flow_name: str | None = None,
        tags: list[str] | None = None,
        calibration_run: RunIdentity | None = None,
        approved_plan: ApprovedPlanContract | None = None,
    ) -> ExecuteFlowResponse:
        """Run a validated calibration spec through the system calibration run deployment.

        The caller (``CalibrationRunService``) has already validated the
        spec; this only claims the execution lock, creates the Prefect run, and
        pre-creates the execution row, exactly as a saved flow would.
        ``approved_plan`` (``ApprovedCalibrationPlan`` as JSON) is passed for a run of a stored
        plan, so the worker checks the run against it before measuring; a spec run sends none.
        """
        if approved_plan is not None:
            # Resolved and checked in the same read, so the run goes to the deployment whose
            # schema was checked, never to one that would ignore the approval.
            deployment_id = await self.approved_plan_deployment(backend_name)
        else:
            target = backend_deployment(CALIBRATION_RUN_DEPLOYMENT, backend_name)
            deployment_id = await self._system_deployment(
                target.name,
                unavailable_detail=target.unavailable_detail(CALIBRATION_RUN_UNAVAILABLE),
            )

        # An unnamed run stays unnamed for the worker, which then names each step's
        # execution after the step alone; only the scheduled row needs a label now.
        run_name = flow_name or (str(spec["name"]) if spec.get("name") else None)
        name = run_name or first_step_name(spec)
        all_tags = sorted({*(tags or []), *(spec.get("tags") or [])})
        parameters = calibration_run_parameters(
            spec=spec,
            chip_id=chip_id,
            username=username,
            project_id=project_id,
            flow_name=run_name,
            tags=all_tags,
            backend_name=backend_name,
            approved_plan=approved_plan,
        )
        logger.info(
            "Executing calibration run '%s' on chip %s (deployment=%s, steps=%s)",
            name,
            chip_id,
            deployment_id,
            len(spec.get("steps") or []),
        )

        try:
            result = await self._coordinator.dispatch_run(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                name=name,
                deployment_id=deployment_id,
                parameters=parameters,
                tags=all_tags,
                workflow=True,
                note=calibration_note_of(calibration_run),
                context=with_calibration_run({}, calibration_run) or None,
            )
        except FlowDispatchError as exc:
            raise OperationFailedError(
                code=CALIBRATION_RUN_DISPATCH_FAILED,
                message=f"Failed to execute calibration run '{name}'",
            ) from exc

        logger.info("Calibration flow run created: %s", result.flow_run_id)
        return execute_response(result, f"Calibration run '{name}' started", calibration_run)

    async def approved_plan_deployment(self, backend_name: str | None = None) -> UUID:
        """The calibration run deployment of ``backend_name``'s work pool, when it accepts an approved plan.

        A stored plan's run is dispatched only to a deployment whose recorded parameter
        schema advertises ``APPROVED_PLAN_CONTRACT`` on ``approved_plan``. A deployment
        registered from older code has no such parameter (Prefect would drop it, and the run
        would measure unchecked), and one registered before schemas were recorded has no
        schema; both, and a schema that cannot be read, are refused with 503 and nothing is
        dispatched. The schema shows the signature the deployment was registered with, not
        which code a worker runs: the guarantee is that QDash never sends a stored plan to a
        deployment that did not declare it checks one.
        """
        target = backend_deployment(CALIBRATION_RUN_DEPLOYMENT, backend_name)
        try:
            deployment = await self._coordinator.read_deployment(target.name)
        except SystemDeploymentUnavailable as exc:
            raise ExternalDependencyError(
                target.unavailable_detail(CALIBRATION_RUN_UNAVAILABLE)
            ) from exc
        advertised = approved_plan_contract(deployment.parameter_schema)
        # Exactly the integer: a bool or a float that compares equal is not this contract.
        if type(advertised) is not int or advertised != APPROVED_PLAN_CONTRACT:
            found = "none" if advertised is None else repr(advertised)
            logger.error(
                "Calibration run deployment %s does not accept approved plans (contract %s, need %s)",
                deployment.id,
                found,
                APPROVED_PLAN_CONTRACT,
            )
            raise ExternalDependencyError(
                "The calibration run deployment does not accept approved plans "
                f"(contract {found}, need {APPROVED_PLAN_CONTRACT}); the worker must be "
                "restarted with the current code to register it. Nothing was started."
            )
        return deployment.id

    async def execute_agent_candidate_apply(
        self,
        *,
        project_id: str,
        session_id: str,
        commit_id: str,
        push_to_github: bool,
        dispatch_token: str | None = None,
    ) -> ExecuteFlowResponse:
        """Dispatch worker-side application of one audited agent candidate commit."""
        try:
            deployment = await self._coordinator.read_deployment(AGENT_CANDIDATE_APPLY_DEPLOYMENT)
        except SystemDeploymentUnavailable as exc:
            detail = "Agent candidate apply deployment is not available"
            raise ExternalDependencyError(detail) from exc
        parameters = agent_apply_parameters(
            deployment,
            project_id=project_id,
            session_id=session_id,
            commit_id=commit_id,
            push_to_github=push_to_github,
            dispatch_token=dispatch_token,
        )
        try:
            operation_id = await self._coordinator.dispatch_background(
                deployment_id=deployment.id,
                parameters=parameters,
                idempotency_key=agent_apply_idempotency_key(commit_id, dispatch_token),
            )
        except FlowDispatchError as exc:
            raise OperationFailedError(
                code=AGENT_APPLY_DISPATCH_FAILED,
                message=f"Failed to dispatch agent candidate apply of commit '{commit_id}'",
            ) from exc

        settings = get_settings()
        return ExecuteFlowResponse(
            execution_id=operation_id,
            flow_run_id=operation_id,
            flow_run_url=f"{settings.prefect_public_url}/runs/flow-run/{operation_id}",
            qdash_ui_url=f"{settings.public_url}/",
            message=f"Agent candidate commit '{commit_id}' queued for backend application",
        )

    async def _system_deployment(
        self,
        deployment_name: str,
        *,
        unavailable_detail: str = _SYSTEM_DEPLOYMENT_UNAVAILABLE,
    ) -> UUID:
        """Resolve a system deployment or report it as not started yet."""
        try:
            return await self._coordinator.read_deployment_id(deployment_name)
        except SystemDeploymentUnavailable as exc:
            raise ExternalDependencyError(unavailable_detail) from exc
