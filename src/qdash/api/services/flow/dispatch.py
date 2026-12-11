"""What a flow launch sends: prepared saved-flow runs and system-flow parameters.

Nothing here reaches Prefect or a store; ``FlowService`` builds a dispatch from these and
hands it to the ``ExecutionCoordinator``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.common.config.plugins import get_backend_work_pool
from qdash.common.work_pools import DEFAULT_WORK_POOL, system_deployment_name
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec, step_name
from qdash.datamodel.calibration_plan import APPROVED_PLAN_CONTRACT_KEY
from qdash.datamodel.run import RUN_CONTEXT_KEY
from qdash.repository.run_ledger import NOTE_RUN_KEY, NOTE_SESSION_KEY, UNGROUPED_MARKER

if TYPE_CHECKING:
    from qdash.api.services.flow.execution import DispatchResult
    from qdash.api.services.flow.types import (
        ApprovedPlanContract,
        CalibrationPipelineFlowParameters,
        CalibrationRunNote,
        FlowRunContext,
        SingleTaskFlowParameters,
    )
    from qdash.datamodel.run import RunIdentity

SINGLE_TASK_DEPLOYMENT = "single-task-executor/system-single-task"
PIPELINE_DEPLOYMENT = "calibration-pipeline/system-calibration-pipeline"
PIPELINE_UNAVAILABLE = (
    "Calibration pipeline deployment not available. The worker may not have started yet."
)
_UNNAMED_PIPELINE_LABEL = "calibration-pipeline"


@dataclass(frozen=True, slots=True)
class BackendDeployment:
    """The system deployment that serves one backend, on that backend's work pool."""

    name: str
    work_pool: str

    def unavailable_detail(self, detail: str) -> str:
        """``detail``, naming the pool's worker when the backend has a pool of its own."""
        if self.work_pool == DEFAULT_WORK_POOL:
            return detail
        return (
            f"{detail} No worker has registered it on work pool '{self.work_pool}'; start one "
            f"with QDASH_WORKER_ROLE=backend QDASH_WORK_POOL={self.work_pool}."
        )


def backend_deployment(deployment_name: str, backend_name: str | None) -> BackendDeployment:
    """The copy of a system deployment that runs on ``backend_name``'s work pool.

    ``None`` means the deployment's default backend, which is also what the worker runs.
    """
    work_pool = get_backend_work_pool(backend_name)
    return BackendDeployment(
        name=system_deployment_name(deployment_name, work_pool), work_pool=work_pool
    )


def _empty_context() -> FlowRunContext:
    return {}


@dataclass(frozen=True)
class PreparedFlowRun:
    """What the launch of a checked saved-flow request sends to Prefect."""

    name: str
    project_id: str
    username: str
    chip_id: str
    deployment_id: str
    # A saved flow's own parameters, which the flow's signature defines.
    parameters: dict[str, Any]
    tags: list[str]
    context: FlowRunContext = field(default_factory=_empty_context)
    session_name: str | None = None
    """The ``@calibration_flow(session_name=...)`` literal, for an automatic session's name."""


def with_calibration_run(
    context: FlowRunContext, calibration_run: RunIdentity | None
) -> FlowRunContext:
    """The flow-run context with the run identity the worker stamps on every step."""
    if calibration_run is None:
        return {**context}
    return {**context, RUN_CONTEXT_KEY: calibration_run.model_dump()}


def calibration_note_of(calibration_run: RunIdentity | None) -> CalibrationRunNote:
    """The note keys of the execution QDash pre-creates for a run."""
    if calibration_run is None:
        return {}
    note: CalibrationRunNote = {NOTE_RUN_KEY: calibration_run.run_id}
    if calibration_run.calibration_session_id is not None:
        note[NOTE_SESSION_KEY] = calibration_run.calibration_session_id
    return note


def approved_plan_contract(schema: Mapping[str, Any] | None) -> object:
    """The approved-plan contract a deployment's parameter schema advertises, if any.

    Anything but a schema with an ``approved_plan`` property that names the contract gives
    ``None``; the value is returned as found, so the caller compares it exactly.
    """
    if not isinstance(schema, Mapping):
        return None
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return None
    parameter = properties.get("approved_plan")
    if not isinstance(parameter, Mapping):
        return None
    return parameter.get(APPROVED_PLAN_CONTRACT_KEY)


def first_step_name(spec: Mapping[str, Any]) -> str:
    """The name the worker gives an unnamed run's first step execution.

    The scheduled row the API pre-creates becomes that execution, so it carries the
    same name. A spec that does not parse (the route always sends a validated one)
    falls back to the pipeline flow's name.
    """
    try:
        parsed = CalibrationPipelineSpec.model_validate(spec)
    except ValueError:
        return _UNNAMED_PIPELINE_LABEL
    return step_name(parsed.steps[0])


def execute_response(
    result: DispatchResult,
    message: str,
    calibration_run: RunIdentity | None = None,
) -> ExecuteFlowResponse:
    """Map a dispatched run onto the API response, falling back to the flow run ID."""
    return ExecuteFlowResponse(
        execution_id=result.execution_id or result.flow_run_id,
        flow_run_id=result.flow_run_id,
        flow_run_url=result.flow_run_url,
        qdash_ui_url=result.qdash_ui_url,
        message=message,
        calibration_session_id=(
            calibration_run.calibration_session_id if calibration_run is not None else None
        ),
        calibration_run_id=calibration_run.run_id if calibration_run is not None else None,
    )


def single_task_context(calibration_run: RunIdentity | None, *, ungrouped: bool) -> FlowRunContext:
    """A single-task run's context: its run, or the marker that keeps it out of any group."""
    if ungrouped and calibration_run is None:
        return {RUN_CONTEXT_KEY: {UNGROUPED_MARKER: True}}
    return with_calibration_run({}, calibration_run)


def single_task_parameters(
    *,
    username: str,
    chip_id: str,
    qid: str,
    task_name: str,
    source_execution_id: str | None,
    project_id: str,
    flow_name: str,
    tags: list[str] | None,
    source_task_id: str | None,
    parameter_overrides: dict[str, dict[str, Any]] | None,
    update_calibration_parameters: bool,
    update_params: bool,
    reconfigure: bool,
    backend_name: str | None,
    default_run_parameters: dict[str, Any] | None,
    task_run_parameters: dict[str, dict[str, Any]] | None,
) -> SingleTaskFlowParameters:
    """The parameters of one single-task run."""
    return {
        "username": username,
        "chip_id": chip_id,
        "qid": qid,
        "task_name": task_name,
        "source_execution_id": source_execution_id,
        "project_id": project_id,
        "flow_name": flow_name,
        "tags": tags or [],
        "source_task_id": source_task_id,
        "parameter_overrides": parameter_overrides,
        "update_calibration_parameters": update_calibration_parameters,
        "update_params": update_params,
        "reconfigure": reconfigure,
        "backend_name": backend_name,
        "default_run_parameters": default_run_parameters,
        "task_run_parameters": task_run_parameters,
    }


def calibration_pipeline_parameters(
    *,
    spec: dict[str, Any],
    chip_id: str,
    username: str,
    project_id: str,
    flow_name: str | None,
    tags: list[str],
    backend_name: str | None,
    approved_plan: ApprovedPlanContract | None,
) -> CalibrationPipelineFlowParameters:
    """The parameters of one pipeline run; ``approved_plan`` only for a stored plan's run."""
    parameters: CalibrationPipelineFlowParameters = {
        "username": username,
        "chip_id": chip_id,
        "spec": spec,
        "project_id": project_id,
        "flow_name": flow_name,
        "tags": tags,
        "backend_name": backend_name,
    }
    if approved_plan is not None:
        parameters["approved_plan"] = approved_plan
    return parameters
