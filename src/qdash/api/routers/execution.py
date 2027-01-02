"""Execution router for QDash API.

This module provides HTTP endpoints for execution-related operations.
Business logic is delegated to ExecutionService for better testability.
"""

from __future__ import annotations

import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException

from qdash.api.dependencies import get_execution_group_service
from qdash.api.dependencies.aliases import (
    ExecutionServiceDep,
    ExecutionTriageServiceDep,
    FlowServiceDep,
)
from qdash.api.lib.cache_control import IMMUTABLE_ARTIFACT_CACHE_CONTROL
from qdash.api.lib.figure_media import figure_media_type, figure_security_headers
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.error import Detail, OperationErrorDetail
from qdash.api.schemas.execution import (
    ArtifactMetadataResponse,
    ArtifactPreviewResponse,
    CancelExecutionResponse,
    ExecutionActivityGranularity,
    ExecutionActivityResponse,
    ExecutionAvailabilityRequest,
    ExecutionAvailabilityResponse,
    ExecutionGraphResponse,
    ExecutionGroupListParams,
    ExecutionListParams,
    ExecutionLockStatusResponse,
    ExecutionResponseDetail,
    ListExecutionsResponse,
)
from qdash.api.schemas.execution_group import (
    AgentSessionGraphResponse,
    ListExecutionGroupsResponse,
)
from qdash.api.schemas.execution_triage import (
    ExecutionTriageResponse,
    ExecutionTriagesResponse,
    TriageExecutionRequest,
)
from qdash.api.services.artifact_preview_service import (
    artifact_media_type,
    describe_artifact,
    preview_netcdf,
)
from qdash.api.services.execution import MAX_SIX_HOUR_ACTIVITY_DAYS
from qdash.api.services.execution_group_service import ExecutionGroupService
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    resolve_served_calib_data_path,
)

router = APIRouter()

logger = logging.getLogger(__name__)


def _figure_headers(path: Path) -> dict[str, str]:
    return {"Cache-Control": IMMUTABLE_ARTIFACT_CACHE_CONTROL, **figure_security_headers(path)}


def _served_file(path: str) -> Path:
    """Resolve a requested calibration data file, or 404.

    These endpoints are reachable without a token (``<img>`` and download links
    cannot send one), so a path outside the calibration data tree is reported
    exactly like a missing file.
    """
    try:
        resolved_path = resolve_served_calib_data_path(path)
    except PathOutsideCalibData:
        raise HTTPException(status_code=404, detail=f"File not found: {path}") from None
    if not resolved_path.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    return resolved_path


@router.get(
    "/executions/figure",
    responses={404: {"model": Detail}},
    response_class=FileResponse,
    summary="Get a calibration figure by its path",
    operation_id="getFigureByPath",
)
def get_figure_by_path(path: str) -> FileResponse:
    """Fetch a calibration figure by its file path.

    Retrieves a PNG image file from the server's filesystem and returns it
    as a streaming response.

    Parameters
    ----------
    path : str
        Path of the calibration figure image as the task result lists it, relative to the
        calibration data root or absolute in older results

    Returns
    -------
    FileResponse
        PNG image data as a file response with media type "image/png"

    Raises
    ------
    HTTPException
        404 if the file does not exist at the specified path

    """
    resolved_path = _served_file(path)
    # The docstring above is the published OpenAPI description, so it is left as is.
    # A FigureArtifact can also store SVG, WebP, or JPEG, served with its own media type;
    # an SVG also gets a sandboxing CSP. FileResponse sets Content-Length, avoiding
    # chunked encoding.
    return FileResponse(
        resolved_path,
        media_type=figure_media_type(resolved_path),
        headers=_figure_headers(resolved_path),
    )


@router.get(
    "/executions/artifact",
    responses={404: {"model": Detail}},
    response_class=FileResponse,
    summary="Download a calibration artifact by its path",
    operation_id="downloadArtifactByPath",
)
def download_artifact_by_path(path: str) -> FileResponse:
    """Download a calibration artifact such as figure JSON or raw NetCDF data."""
    resolved_path = _served_file(path)
    return FileResponse(
        resolved_path,
        media_type=artifact_media_type(resolved_path),
        filename=resolved_path.name,
        headers={**_figure_headers(resolved_path), "X-Content-Type-Options": "nosniff"},
    )


def _unique_archive_name(path: Path, used_names: set[str]) -> str:
    """Return a stable, unique basename for a ZIP member."""
    candidate = path.name
    counter = 2
    while candidate in used_names:
        candidate = f"{path.stem}_{counter}{path.suffix}"
        counter += 1
    used_names.add(candidate)
    return candidate


@router.get(
    "/executions/artifacts/archive",
    responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
        404: {"model": Detail},
    },
    response_class=FileResponse,
    summary="Download calibration artifacts as a ZIP archive",
    operation_id="downloadArtifactsAsArchive",
)
def download_artifacts_as_archive(
    paths: Annotated[list[str], Query(min_length=1, max_length=100)],
) -> FileResponse:
    """Download multiple figure JSON and raw NetCDF artifacts as one ZIP file."""
    resolved_paths = [_served_file(path) for path in paths]

    with NamedTemporaryFile(delete=False, suffix=".zip") as temporary_file:
        archive_path = Path(temporary_file.name)

    try:
        used_names: set[str] = set()
        with ZipFile(archive_path, mode="w", compression=ZIP_DEFLATED) as zip_file:
            for resolved_path in resolved_paths:
                zip_file.write(
                    resolved_path,
                    arcname=_unique_archive_name(resolved_path, used_names),
                )
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise

    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename="artifacts.zip",
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )


@router.get(
    "/executions/artifact/metadata",
    responses={404: {"model": Detail}},
    response_model=ArtifactMetadataResponse,
    summary="Get the file metadata of a calibration artifact",
    operation_id="getArtifactMetadata",
)
def get_artifact_metadata(path: str) -> ArtifactMetadataResponse:
    """Return the name, format, media type, and size of an artifact in any format.

    Raw data a plugin stores in a format QDash cannot preview, such as HDF5, NPZ, or
    Parquet, is described here so the UI can show it and offer a download.
    """
    return describe_artifact(_served_file(path))


@router.get(
    "/executions/artifact/preview",
    responses={400: {"model": Detail}, 404: {"model": Detail}},
    response_model=ArtifactPreviewResponse,
    summary="Preview a NetCDF calibration artifact",
    operation_id="previewArtifactByPath",
)
def preview_artifact_by_path(path: str) -> ArtifactPreviewResponse:
    """Return a size-limited table preview of a NetCDF calibration artifact."""
    resolved_path = _served_file(path)
    if resolved_path.suffix.lower() != ".nc":
        raise HTTPException(status_code=400, detail="Only NetCDF (.nc) artifacts can be previewed")
    try:
        return preview_netcdf(resolved_path)
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to preview NetCDF artifact: {error}",
        ) from error


@router.get(
    "/executions/lock-status",
    summary="Get the execution lock status",
    operation_id="getExecutionLockStatus",
    response_model=ExecutionLockStatusResponse,
)
def get_execution_lock_status(
    ctx: ProjectContextDep,
    execution_service: ExecutionServiceDep,
) -> ExecutionLockStatusResponse:
    """Fetch the current status of the execution lock.

    The execution lock prevents concurrent calibration workflows from running
    simultaneously. This endpoint checks whether a lock is currently held.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    execution_service : ExecutionService
        Service for execution operations

    Returns
    -------
    ExecutionLockStatusResponse
        Response containing lock status (True if locked, False if available)

    """
    return execution_service.get_lock_status(ctx.project_id)


@router.post(
    "/executions/check-availability",
    response_model=ExecutionAvailabilityResponse,
    summary="Check resource availability without starting an execution",
    operation_id="checkExecutionAvailability",
    responses={404: {"model": Detail}, 503: {"model": Detail}},
)
def check_execution_availability(
    request: ExecutionAvailabilityRequest,
    ctx: ProjectContextDep,
    flow_service: FlowServiceDep,
) -> ExecutionAvailabilityResponse:
    """Read project-scoped hardware conflicts; this does not reserve resources."""
    return flow_service.check_execution_availability(request, ctx.project_id)


@router.get(
    "/executions",
    response_model=ListExecutionsResponse,
    summary="List executions",
    operation_id="listExecutions",
)
def list_executions(
    ctx: ProjectContextDep,
    execution_service: ExecutionServiceDep,
    params: Annotated[ExecutionListParams, Query()],
) -> ListExecutionsResponse:
    """List executions for a given chip with pagination, optionally for one calendar day.

    Parameters
    ----------
    ctx : ProjectContext
        Project context with user and project information
    execution_service : ExecutionService
        Service for execution operations
    chip_id : str
        ID of the chip to fetch executions for
    skip : int
        Number of items to skip (default: 0)
    limit : int
        Number of items to return (default: 20, max: 100)

    Returns
    -------
    ListExecutionsResponse
        Wrapped list of executions for the chip

    """
    logger.debug(
        "Listing executions for chip %s, project: %s, skip: %s, limit: %s",
        params.chip_id,
        ctx.project_id,
        params.skip,
        params.limit,
    )
    executions = execution_service.list_executions(
        project_id=ctx.project_id,
        chip_id=params.chip_id,
        skip=params.skip,
        limit=params.limit,
        date=params.date,
        timezone=params.timezone,
    )
    total = execution_service.count_executions(
        project_id=ctx.project_id,
        chip_id=params.chip_id,
        date=params.date,
        timezone=params.timezone,
    )
    return ListExecutionsResponse(
        executions=executions,
        total=total,
        skip=params.skip,
        limit=params.limit,
    )


@router.get(
    "/executions/groups",
    response_model=ListExecutionGroupsResponse,
    summary="List executions with agent sessions grouped",
    operation_id="listExecutionGroups",
)
def list_execution_groups(
    ctx: ProjectContextDep,
    group_service: Annotated[ExecutionGroupService, Depends(get_execution_group_service)],
    params: Annotated[ExecutionGroupListParams, Query()],
) -> ListExecutionGroupsResponse:
    """List a chip's executions newest first, with each agent session as one row.

    A session row holds the real executions the session's actions dispatched, linked through
    the session's action records; a tag alone does not group an execution. Rows are grouped
    before pagination, so a session is never split across pages and no execution is listed
    twice. ``total`` counts rows and ``total_executions`` counts executions. A session row is
    ordered by its latest activity (its latest measurement start, or its creation before the
    first). The session's status is its own; each child keeps its execution's status.
    """
    return group_service.list_groups(
        project_id=ctx.project_id,
        chip_id=params.chip_id,
        skip=params.skip,
        limit=params.limit,
        date=params.date,
        timezone=params.timezone,
    )


@router.get(
    "/executions/groups/agent-sessions/{session_id}",
    response_model=AgentSessionGraphResponse,
    responses={404: {"model": Detail}},
    summary="Get an agent session as a graph over its executions",
    operation_id="getAgentSessionGraph",
)
def get_agent_session_graph(
    session_id: str,
    ctx: ProjectContextDep,
    group_service: Annotated[ExecutionGroupService, Depends(get_execution_group_service)],
) -> AgentSessionGraphResponse:
    """Return one agent session's measurements, proposals, decisions, and interventions.

    Nodes are typed and carry ids of the authoritative records (actions, executions, task
    results, decisions, interventions), not raw data. Edges are typed: ``sequence`` is the
    order measurements were dispatched; the other kinds come from references in the records.
    It is a live read, not a snapshot; the session audit endpoints hold the full record.
    A session of another project is not found.
    """
    return group_service.get_session_graph(project_id=ctx.project_id, session_id=session_id)


@router.get(
    "/executions/activity",
    response_model=ExecutionActivityResponse,
    summary="Count executions per day or per 6-hour slot",
    operation_id="getExecutionActivity",
)
def get_execution_activity(
    ctx: ProjectContextDep,
    execution_service: ExecutionServiceDep,
    chip_id: Annotated[
        str | None,
        Query(
            description="Chip ID to count executions for; omit to count every chip in the project"
        ),
    ] = None,
    days: Annotated[int, Query(ge=1, le=365, description="Trailing window in calendar days")] = 30,
    timezone: Annotated[
        str, Query(description="IANA time zone used to assign executions to buckets")
    ] = "UTC",
    granularity: Annotated[
        ExecutionActivityGranularity,
        Query(
            description=(
                "Bucket length: `day` (default) or `6h`. `6h` returns `days` x 4 buckets "
                f"and accepts at most {MAX_SIX_HOUR_ACTIVITY_DAYS} days"
            )
        ),
    ] = "day",
) -> ExecutionActivityResponse:
    """Count executions per bucket, by status, over a trailing window.

    With ``chip_id`` only that chip's executions count; without it, every execution in the
    caller's current project counts. Executions of other projects are never included.
    Every bucket of the window is returned, empty ones included, so a chart can draw a
    continuous axis. Buckets follow wall-clock time in ``timezone`` so they match what the
    user sees: one per calendar day ending today, or with ``granularity=6h`` four per day
    (local 00:00, 06:00, 12:00, 18:00) ending with the slot that contains the current time.
    Each bucket carries its ``start`` and exclusive ``end``.
    """
    return execution_service.get_execution_activity(
        project_id=ctx.project_id,
        chip_id=chip_id,
        days=days,
        timezone=timezone,
        granularity=granularity,
    )


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionResponseDetail,
    summary="Get an execution by its ID",
    operation_id="getExecution",
)
def get_execution(
    execution_id: str,
    ctx: ProjectContextDep,
    execution_service: ExecutionServiceDep,
    include_tasks: Annotated[
        bool,
        Query(
            description=(
                "Include every task result of the execution. When false, they are not read "
                "and task is empty; the other fields are unchanged."
            )
        ),
    ] = True,
    include_run_progress: Annotated[
        bool,
        Query(
            description=(
                "Include the progress of the whole run the execution is a step of. When false, "
                "the task results of the run's steps are not read and run_progress is null."
            )
        ),
    ] = True,
) -> ExecutionResponseDetail:
    """Return the execution detail by its ID.

    Parameters
    ----------
    execution_id : str
        ID of the execution to fetch
    ctx : ProjectContext
        Project context with user and project information
    execution_service : ExecutionService
        Service for execution operations
    include_tasks : bool
        Whether to read and return the execution's task results
    include_run_progress : bool
        Whether to read and return the progress of the execution's run

    Returns
    -------
    ExecutionResponseDetail
        Detailed execution information

    """
    logger.debug("Fetching execution %s, project: %s", execution_id, ctx.project_id)
    execution = execution_service.get_execution(
        ctx.project_id,
        execution_id,
        include_tasks=include_tasks,
        include_run_progress=include_run_progress,
    )
    if execution is None:
        raise HTTPException(status_code=404, detail=f"Execution {execution_id} not found")
    return execution


@router.get(
    "/executions/{execution_id}/graph",
    response_model=ExecutionGraphResponse,
    summary="Get an execution's tasks aggregated by planned call",
    operation_id="getExecutionGraph",
    responses={404: {"model": Detail, "description": "No execution with this ID"}},
)
def get_execution_graph(
    execution_id: str,
    ctx: ProjectContextDep,
    execution_service: ExecutionServiceDep,
    include_qids: Annotated[
        bool,
        Query(
            description=(
                "Include every target in each node's qids. When false, qids is empty; "
                "qid_count and sample_qids are always set."
            )
        ),
    ] = True,
    include_tasks: Annotated[
        bool,
        Query(
            description=(
                "Include lightweight per-task entries for per-target matrix rendering in the DAG."
            )
        ),
    ] = False,
) -> ExecutionGraphResponse:
    """Return the execution's tasks as one node per planned call, with their status counts.

    The graph's size follows the plan rather than the number of targets, so a run on
    1,024 qubits stays a handful of nodes. A Prefect flow-run ID is accepted as an alias
    of the execution it created.
    """
    graph = execution_service.get_execution_graph(
        ctx.project_id,
        execution_id,
        include_qids=include_qids,
        include_tasks=include_tasks,
    )
    if graph is None:
        raise HTTPException(status_code=404, detail=f"Execution {execution_id} not found")
    return graph


@router.post(
    "/executions/{execution_id}/triage",
    response_model=ExecutionTriageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a read-only AI diagnosis of an ended execution",
    operation_id="triageExecution",
    responses={
        400: {
            "model": Detail,
            "description": (
                "The Agent is disabled on this server, chat_model is not a configured chat "
                "model, or evaluation_model is not a configured evaluation model"
            ),
        },
        403: {"model": Detail, "description": "The caller may not run the Agent's turn"},
        404: {
            "model": Detail,
            "description": "The execution, or its qubit or task result in scope, does not exist",
        },
        409: {
            "model": Detail,
            "description": (
                "The execution has not ended, or a diagnosis of the same execution, qubit, "
                "and task result is already pending or running"
            ),
        },
        503: {
            "model": Detail,
            "description": "No chat model has its API key set in the agent runtime",
        },
    },
)
async def triage_execution(
    execution_id: str,
    ctx: EditorProjectContextDep,
    service: ExecutionTriageServiceDep,
    body: Annotated[TriageExecutionRequest | None, Body()] = None,
) -> ExecutionTriageResponse:
    """Diagnose the execution's failed and warned task results with the Agent, read-only.

    The deterministic gate runs in this request. When it flags nothing, the diagnosis is
    returned ``skipped_clean`` and no model is called. Otherwise it is returned ``pending`` and
    one read-only Agent turn runs in the background in a chat of the caller; it never runs a
    task or takes the execution lock. ``qid`` and ``task_id`` narrow it to one qubit or one
    task result. ``chat_model`` and ``thinking`` choose the Agent model and its thinking level
    for this diagnosis; unset, the default chat model runs at its configured effort.
    ``evaluation_model`` chooses the evaluation model the Agent passes to ``qcal_evaluate``;
    unset, the first available configured evaluation model is used, if any. Poll
    ``GET /executions/{execution_id}/triage`` for its progress.
    """
    request = body or TriageExecutionRequest()
    try:
        return await service.trigger(
            project_id=ctx.project_id,
            execution_id=execution_id,
            username=ctx.user.username,
            qid=request.qid,
            task_id=request.task_id,
            chat_model=request.chat_model,
            thinking=request.thinking,
            evaluation_model=request.evaluation_model,
            include_provenance=request.include_provenance,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Starting the diagnosis of execution %s failed", execution_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"The diagnosis of execution {execution_id} could not be started",
        ) from exc


@router.get(
    "/executions/{execution_id}/triage",
    response_model=ExecutionTriagesResponse,
    summary="Get the AI diagnoses of an execution",
    operation_id="getExecutionTriage",
    responses={404: {"model": Detail}},
)
def get_execution_triage(
    execution_id: str,
    ctx: ProjectContextDep,
    service: ExecutionTriageServiceDep,
) -> ExecutionTriagesResponse:
    """Return the execution's recent diagnoses, newest first, of every scope.

    ``latest`` is the newest diagnosis of the whole execution; a diagnosis narrowed to a
    qubit or task result is only in ``evaluations``.
    """
    return service.for_execution(ctx.project_id, execution_id)


@router.post(
    "/executions/{flow_run_id}/cancel",
    response_model=CancelExecutionResponse,
    summary="Cancel a running or scheduled execution",
    operation_id="cancelExecution",
    responses={
        500: {"model": OperationErrorDetail, "description": "The execution could not be cancelled"},
    },
)
async def cancel_execution(
    flow_run_id: str,
    ctx: EditorProjectContextDep,
    execution_service: ExecutionServiceDep,
) -> CancelExecutionResponse:
    """Cancel a running or scheduled execution via Prefect.

    Sends a cancellation request to Prefect for the specified flow run.
    The flow_run_id is the Prefect flow run UUID, which can be obtained from
    the execution detail's note.flow_run_id field.
    Only executions in SCHEDULED, PENDING, RUNNING, or PAUSED state can be cancelled.

    Parameters
    ----------
    flow_run_id : str
        Prefect flow run UUID
    ctx : ProjectContext
        Project context with user and project information
    execution_service : ExecutionService
        Service for execution operations

    Returns
    -------
    CancelExecutionResponse
        Cancellation result with status

    """
    return await execution_service.cancel_execution(
        flow_run_id=flow_run_id,
        project_id=ctx.project_id,
    )
