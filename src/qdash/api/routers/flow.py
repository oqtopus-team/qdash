"""API router for user-defined flows and scheduling."""

from logging import getLogger
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from qdash.api.dependencies import (
    get_calibration_session_service,
    get_flow_schedule_service,
    get_flow_service,
)
from qdash.api.lib.project import ProjectContext, get_project_context, get_project_context_editor
from qdash.api.schemas.error import Detail, OperationErrorDetail
from qdash.api.schemas.flow import (
    ArchiveFlowRequest,
    ArchiveFlowResponse,
    DeleteScheduleResponse,
    ExecuteFlowRequest,
    ExecuteFlowResponse,
    FlowExecutionPlanResponse,
    FlowTemplate,
    FlowTemplateWithCode,
    GetFlowResponse,
    ListFlowSchedulesResponse,
    ListFlowsResponse,
    MoveFlowRequest,
    MoveFlowResponse,
    SaveFlowRequest,
    SaveFlowResponse,
    ScheduleFlowRequest,
    ScheduleFlowResponse,
    UpdateScheduleRequest,
    UpdateScheduleResponse,
)
from qdash.api.schemas.source_format import FormatSourceRequest, FormatSourceResponse
from qdash.api.services.calibration_run_launch import launch_run
from qdash.api.services.calibration_session_service import CalibrationSessionService
from qdash.api.services.flow import FlowService
from qdash.api.services.flow_schedule_service import FlowScheduleService
from qdash.api.services.source_format_service import format_source
from qdash.datamodel.run import RunKind

router = APIRouter()
logger = getLogger("uvicorn.app")


# Static Path Endpoints (MUST be defined before /flow/{name} to avoid conflicts)


@router.post(
    "/flows",
    summary="Save a flow",
    operation_id="saveFlow",
    responses={
        409: {
            "model": Detail,
            "description": "create_only is set and a flow with this name already exists",
        },
        500: {
            "model": OperationErrorDetail,
            "description": "The flow file, its deployment or its metadata could not be saved",
        },
    },
)
async def save_flow(
    request: SaveFlowRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> SaveFlowResponse:
    """Save a Flow to file system and MongoDB.

    By default the save creates the flow or overwrites an existing one. With
    ``create_only`` it only creates a new flow, and an existing name returns 409
    without changing the stored flow.
    """
    return await service.save_flow(request, ctx.user.username, ctx.project_id)


@router.post(
    "/flows/format",
    summary="Format flow source without saving it",
    operation_id="formatFlowSource",
    responses={
        413: {"model": Detail, "description": "The source exceeds the formatting size limit"},
        503: {"model": Detail, "description": "The formatter could not run"},
    },
)
def format_flow_source(
    request: FormatSourceRequest,
    _ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
) -> FormatSourceResponse:
    """Format Python source with the project's Ruff settings.

    The source is parsed by Ruff, never imported or executed, and nothing is saved. A
    source that cannot be parsed returns ``syntax_error`` with the input unchanged.
    """
    return format_source(request.source)


@router.get(
    "/flows",
    summary="List all flows",
    operation_id="listFlows",
    responses={
        500: {"model": OperationErrorDetail, "description": "The flows could not be listed"},
    },
)
def list_flows(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[FlowService, Depends(get_flow_service)],
    include_archived: Annotated[bool, Query(description="Include archived flows")] = False,
) -> ListFlowsResponse:
    """List the Flows of the current project; archived Flows only with ``include_archived``."""
    return service.list_flows(ctx.user.username, ctx.project_id, include_archived=include_archived)


# Flow Templates Endpoints (static paths - before /flow/{name})


@router.get(
    "/flows/templates",
    summary="List all flow templates",
    operation_id="listFlowTemplates",
    responses={
        500: {"model": OperationErrorDetail, "description": "The templates could not be listed"},
    },
)
def list_flow_templates(
    service: Annotated[FlowService, Depends(get_flow_service)],
    backend: Annotated[
        str | None,
        Query(description="Only templates written for this backend, e.g. qubex or fake"),
    ] = None,
) -> list[FlowTemplate]:
    """List the flow templates, optionally filtered to one backend."""
    return service.list_templates(backend)


@router.get(
    "/flows/templates/{template_id}",
    summary="Get a flow template",
    operation_id="getFlowTemplate",
    responses={
        404: {"model": Detail, "description": "The template or its file is not found"},
        500: {"model": OperationErrorDetail, "description": "The template could not be read"},
    },
)
def get_flow_template(
    template_id: str,
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> FlowTemplateWithCode:
    """Get flow template details including code content."""
    return service.get_template(template_id)


# Flow Helper Files Endpoints (static paths - before /flow/{name})


@router.get(
    "/flows/helpers",
    summary="List flow helper files",
    operation_id="listFlowHelperFiles",
    responses={
        500: {
            "model": OperationErrorDetail,
            "description": "The helper files could not be listed",
        },
    },
)
def list_flow_helper_files(
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> list[str]:
    """List all Python files in the qdash.workflow.service module."""
    return service.list_helper_files()


@router.get(
    "/flows/helpers/{filename}",
    summary="Get flow helper file content",
    operation_id="getFlowHelperFile",
    responses={
        400: {"model": Detail, "description": "The filename is invalid or not a Python file"},
        404: {"model": Detail, "description": "The helper file is not found"},
        500: {"model": OperationErrorDetail, "description": "The helper file could not be read"},
    },
)
def get_flow_helper_file(
    filename: str,
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> str:
    """Get the content of a flow helper file."""
    return service.get_helper_file(filename)


# Flow Schedules Endpoints (static paths - before /flow/{name})


@router.get(
    "/flows/schedules",
    summary="List all flow schedules for current project",
    operation_id="listAllFlowSchedules",
)
async def list_all_flow_schedules(
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    schedule_service: Annotated[FlowScheduleService, Depends(get_flow_schedule_service)],
    limit: int = 50,
    offset: int = 0,
) -> ListFlowSchedulesResponse:
    """List all Flow schedules (cron and one-time) for the current project."""
    return await schedule_service.list_all_schedules(
        ctx.user.username, ctx.project_id, limit=limit, offset=offset
    )


@router.delete(
    "/flows/schedules/{schedule_id}",
    summary="Delete a flow schedule",
    operation_id="deleteFlowSchedule",
    responses={
        400: {"model": Detail, "description": "The schedule ID is malformed"},
        404: {"model": Detail, "description": "The schedule is not found in the project"},
    },
)
async def delete_flow_schedule(
    schedule_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    schedule_service: Annotated[FlowScheduleService, Depends(get_flow_schedule_service)],
) -> DeleteScheduleResponse:
    """Delete a Flow schedule (cron or one-time)."""
    return await schedule_service.delete_schedule(schedule_id, ctx.user.username, ctx.project_id)


@router.patch(
    "/flows/schedules/{schedule_id}",
    summary="Update a flow schedule",
    operation_id="updateFlowSchedule",
    responses={
        400: {
            "model": Detail,
            "description": "The cron expression is invalid or the flow is archived",
        },
        404: {"model": Detail, "description": "The schedule is not found in the project"},
        500: {"model": OperationErrorDetail, "description": "The schedule could not be updated"},
        503: {
            "model": Detail,
            "description": "The flow was archived meanwhile and the schedule could not be paused",
        },
    },
)
async def update_flow_schedule(
    schedule_id: str,
    request: UpdateScheduleRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    schedule_service: Annotated[FlowScheduleService, Depends(get_flow_schedule_service)],
) -> UpdateScheduleResponse:
    """Update a Flow schedule (cron schedules only)."""
    return await schedule_service.update_schedule(
        schedule_id, request, ctx.user.username, ctx.project_id
    )


# Dynamic Path Endpoints (/flow/{name} - MUST be after static paths)


@router.get(
    "/flows/{name}",
    summary="Get flow details",
    operation_id="getFlow",
    responses={
        404: {"model": Detail, "description": "The flow or its source file is not found"},
        500: {"model": OperationErrorDetail, "description": "The flow file could not be read"},
    },
)
def get_flow(
    name: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> GetFlowResponse:
    """Get Flow details including code content."""
    return service.get_flow(name, ctx.user.username, ctx.project_id)


@router.get(
    "/flows/{name}/execution-plan",
    summary="Preview a flow's execution plan",
    operation_id="getFlowExecutionPlan",
    responses={
        400: {"model": Detail, "description": "No chip is selected or saved for the flow"},
        404: {"model": Detail, "description": "The flow, its source or the chip is not found"},
        500: {"model": OperationErrorDetail, "description": "The flow file could not be read"},
    },
)
def get_flow_execution_plan(
    name: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[FlowService, Depends(get_flow_service)],
    chip_id: Annotated[
        str | None, Query(description="Chip to check against; defaults to the flow's chip")
    ] = None,
) -> FlowExecutionPlanResponse:
    """Read the saved source's steps and check manual rounds, without executing anything.

    The source is parsed, never imported or run. Manual rounds are checked against
    the chip's wiring and directed couplings with the checks the worker repeats
    before any target measures. Automatic groups are described, not computed.
    """
    return service.get_execution_plan(name, ctx.user.username, ctx.project_id, chip_id)


@router.post(
    "/flows/{name}/execute",
    summary="Execute a flow",
    operation_id="executeFlow",
    responses={
        400: {
            "model": Detail,
            "description": (
                "The run cannot be recorded as requested, or its triage cannot run "
                "(the Agent is disabled or the run names no chip)"
            ),
        },
        500: {
            "model": OperationErrorDetail,
            "description": "The flow file could not be read or the run could not be started",
        },
    },
)
async def execute_flow(
    name: str,
    request: ExecuteFlowRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[FlowService, Depends(get_flow_service)],
    sessions: Annotated[CalibrationSessionService, Depends(get_calibration_session_service)],
) -> ExecuteFlowResponse:
    """Execute a Flow via Prefect deployment, as one run of a calibration session.

    The run is recorded before it is launched. It joins ``calibration_session_id`` when given
    (refused before launch if that session cannot take it); otherwise an automatic session
    created for it. Every step execution of the run
    carries the run ID, and the session ID when it has one. ``idempotency_key`` makes a retry
    return the recorded run instead of starting another. ``triage`` opts the run into a
    post-run Agent triage of its failed and borderline tasks.
    """
    prepared = service.prepare_flow_run(name, request, ctx.user.username, ctx.project_id)
    return await launch_run(
        sessions,
        project_id=ctx.project_id,
        username=ctx.user.username,
        chip_id=prepared.chip_id,
        kind=RunKind.WORKFLOW,
        run_name=name,
        session_name=prepared.session_name,
        request={
            "flow_name": name,
            "parameters": request.parameters,
            "target_override": (
                request.target_override.model_dump(mode="json")
                if request.target_override is not None
                else None
            ),
        },
        calibration_session_id=request.calibration_session_id,
        idempotency_key=request.idempotency_key,
        triage=request.triage,
        validate=lambda: prepared,
        dispatch=service.dispatch_flow_run,
        # A saved flow claims the whole chip; refuse it before anything is recorded.
        preflight=lambda checked: service.ensure_hardware_available(
            project_id=checked.project_id,
            chip_id=checked.chip_id,
            parameters=checked.parameters,
            workflow=True,
        ),
    )


@router.patch(
    "/flows/{name}/folder",
    summary="Move a flow to another folder",
    operation_id="moveFlow",
)
def move_flow(
    name: str,
    request: MoveFlowRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> MoveFlowResponse:
    """Change the folder a Flow is filed under; its code and deployment are untouched."""
    return service.move_flow(name, ctx.project_id, request.folder)


@router.patch(
    "/flows/{name}/archive",
    summary="Archive or restore a flow",
    operation_id="archiveFlow",
    responses={
        404: {"model": Detail, "description": "The flow is not found"},
        503: {
            "model": Detail,
            "description": (
                "The flow's schedules could not be stopped in Prefect;"
                " the flow's existing archive state is preserved"
            ),
        },
    },
)
async def archive_flow(
    name: str,
    request: ArchiveFlowRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> ArchiveFlowResponse:
    """Archive or restore a Flow.

    An archived Flow is hidden from the default list and is read-only: it cannot be saved,
    moved, executed or scheduled until it is restored. Archiving records the archive, then
    pauses the active cron schedules of its deployment and cancels its scheduled one-time runs;
    if Prefect fails while stopping them, the request fails with 503 and the Flow's existing
    archive state is preserved. Archiving an archived Flow stops its schedules again
    and keeps its ``archived_at``, so a retry converges. Restoring does not resume paused
    schedules or recreate cancelled runs, and restoring an active Flow changes nothing.
    """
    return await service.archive_flow(
        name, ctx.user.username, ctx.project_id, archived=request.archived
    )


@router.delete(
    "/flows/{name}",
    summary="Delete a flow",
    operation_id="deleteFlow",
    responses={
        404: {"model": Detail, "description": "The flow is not found"},
        500: {
            "model": OperationErrorDetail,
            "description": "The flow file or its metadata could not be deleted",
        },
    },
)
async def delete_flow(
    name: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: Annotated[FlowService, Depends(get_flow_service)],
) -> dict[str, str]:
    """Delete a Flow."""
    return await service.delete_flow(name, ctx.user.username, ctx.project_id)


@router.post(
    "/flows/{name}/schedule",
    summary="Schedule a flow execution (cron or one-time)",
    operation_id="scheduleFlow",
    responses={
        400: {
            "model": Detail,
            "description": (
                "The schedule is invalid, the flow is archived, or its deployment is missing"
            ),
        },
        404: {"model": Detail, "description": "The flow or its deployment is not found"},
        409: {"model": Detail, "description": "An identical cron schedule already exists"},
        500: {"model": OperationErrorDetail, "description": "The schedule could not be created"},
        503: {
            "model": Detail,
            "description": "The flow was archived meanwhile and the schedule could not be removed",
        },
    },
)
async def schedule_flow(
    name: str,
    request: ScheduleFlowRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    schedule_service: Annotated[FlowScheduleService, Depends(get_flow_schedule_service)],
) -> ScheduleFlowResponse:
    """Schedule a Flow execution with cron or one-time schedule."""
    return await schedule_service.schedule_flow(name, request, ctx.user.username, ctx.project_id)


@router.get(
    "/flows/{name}/schedules",
    summary="List schedules for a specific flow",
    operation_id="listFlowSchedules",
    responses={
        404: {"model": Detail, "description": "The flow is not found"},
    },
)
async def list_flow_schedules(
    name: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    schedule_service: Annotated[FlowScheduleService, Depends(get_flow_schedule_service)],
    limit: int = 50,
    offset: int = 0,
) -> ListFlowSchedulesResponse:
    """List all schedules (cron and one-time) for a specific Flow."""
    return await schedule_service.list_flow_schedules(
        name, ctx.user.username, ctx.project_id, limit=limit, offset=offset
    )
