"""Task result router for QDash API."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime  # noqa: TC003
from typing import Annotated, Any

from fastapi import APIRouter, Body, Header, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from qdash.api.dependencies.aliases import (
    CalibrationSessionServiceDep,
    FlowServiceDep,
    TaskFileServiceDep,
    TaskResultServiceDep,
)
from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.error import Detail
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.schemas.task_result import (
    DownloadFiguresAsZipRequest,
    LatestTaskResultResponse,
    LatestTaskResultSummaryResponse,
    TaskHistoryResponse,
    TaskResultExcludeRequest,
    TaskResultExcludeResponse,
    TaskResultFilterParams,
    TaskResultListResponse,
    TaskResultPaginationParams,
    TimeSeriesData,
    TimeSeriesTaskResultParams,
)
from qdash.api.services.calibration_run_launch import launch_run
from qdash.api.services.catalog_task_run import resolve_catalog_task, validate_overrides
from qdash.api.services.task_file_service import TaskFileService
from qdash.api.services.task_result_figure_preview import (
    FigureVariant,
    etag_matches,
    render_figure,
)
from qdash.api.services.task_result_service import TaskResultService
from qdash.datamodel.run import RunIdentity, RunKind

router = APIRouter()

logger = logging.getLogger(__name__)


def _validated_reexecution_overrides(
    task_file_service: TaskFileService,
    task_name: str,
    parameter_overrides: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]] | None:
    """Check re-execution overrides against the task definition before starting a run.

    A run parameter the backend's ``SessionRunPolicySpec.session_run_parameters`` lists
    configures the whole session, so it is accepted for every task, checked against the
    policy's declaration, and kept as a run override only for tasks that declare it.
    """
    if parameter_overrides is None or len(parameter_overrides) == 0:
        return parameter_overrides
    unknown_keys = set(parameter_overrides) - {"input", "run"}
    if unknown_keys:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid parameter overrides: unknown keys {sorted(unknown_keys)}",
        )
    task, backend = resolve_catalog_task(task_file_service, task_name, None)
    input_overrides = dict(parameter_overrides.get("input") or {})
    run_overrides = dict(parameter_overrides.get("run") or {})
    policy = get_backend_manifest(backend).session_run_policy
    session_only = {
        name: declaration
        for name, declaration in (policy.session_run_parameters if policy else {}).items()
        if name not in task.run_parameters and name in run_overrides
    }
    if session_only:
        task = task.model_copy(update={"run_parameters": {**task.run_parameters, **session_only}})
    validate_overrides(task, input_overrides, run_overrides)
    for name in session_only:
        run_overrides.pop(name)
    return {"input": input_overrides, "run": run_overrides}


def _reexecution_run_parameters(
    doc: Any,
    parameter_overrides: dict[str, dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """The shared run values the default backend opens a re-execution's session with."""
    # Task results record no backend, so a re-execution names none and the worker runs it
    # on the default backend; the manifest is that backend's.
    policy = get_backend_manifest(None).session_run_policy
    if policy is None or policy.reexecution_run_parameters_builder is None:
        return None
    try:
        built = policy.reexecution_run_parameters_builder(
            (parameter_overrides or {}).get("run") or {},
            doc.run_parameters or {},
            doc.input_parameters or {},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return dict(built) or None


@router.get(
    "/task-results",
    summary="List task results",
    operation_id="listTaskResults",
    response_model=TaskResultListResponse,
    response_model_exclude_none=True,
    responses={400: {"model": Detail, "description": "The cursor is invalid"}},
)
def list_task_results(
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
    filters: Annotated[TaskResultFilterParams, Query()],
    page: Annotated[TaskResultPaginationParams, Query()],
) -> TaskResultListResponse:
    """List task results for cross-task investigation.

    ``step_id`` and ``call_id`` return the results of one planned call, so two
    calls of the same task in one step can be read separately. ``graph_node_id``
    returns exactly the results one node of the execution's graph stands for.
    """
    return service.list_task_results(
        project_id=ctx.project_id,
        status=filters.status,
        chip_id=filters.chip_id,
        task_name=filters.task_name,
        qid=filters.qid,
        execution_id=filters.execution_id,
        username=filters.username,
        start_from=filters.start_from,
        start_to=filters.start_to,
        message_contains=filters.message_contains,
        step_id=filters.step_id,
        call_id=filters.call_id,
        graph_node_id=filters.graph_node_id,
        skip=page.skip,
        limit=page.limit,
        include_counts=page.include_counts,
        sort_order=page.sort_order,
        cursor=page.cursor,
    )


# Qubit Task Results


@router.get(
    "/task-results/qubits/latest",
    summary="Get latest qubit task results",
    operation_id="getLatestQubitTaskResults",
    response_model=LatestTaskResultResponse,
    response_model_exclude_none=True,
)
def get_latest_qubit_task_results(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> LatestTaskResultResponse:
    """Get the latest qubit task results for all qubits on a chip.

    Retrieves the most recent task result for each qubit on the specified chip.
    Results include fidelity threshold status based on x90 gate fidelity.

    Parameters
    ----------
    chip_id : str
        ID of the chip to fetch results for
    task : str
        Name of the task to fetch results for
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    LatestTaskResultResponse
        Task results for all qubits, keyed by qubit ID

    Raises
    ------
    ValueError
        If the chip is not found for the current project

    """
    logger.debug(
        "Getting latest qubit task results for chip %s, task %s, project: %s",
        chip_id,
        task,
        ctx.project_id,
    )
    return service.get_latest_results(ctx.project_id, chip_id, task, "qubit")


@router.get(
    "/task-results/qubits/latest/summary",
    summary="Get latest qubit task result summaries",
    operation_id="getLatestQubitTaskResultSummaries",
    response_model=LatestTaskResultSummaryResponse,
    response_model_exclude_none=True,
)
def get_latest_qubit_task_result_summaries(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> LatestTaskResultSummaryResponse:
    """Get the latest task result of every qubit on a chip, as summaries.

    Selects the same results as `/task-results/qubits/latest` but leaves out parameters,
    notes, and artifact paths. Results are keyed by qubit ID; a qubit without a
    result has a placeholder with status `pending`.
    """
    return service.get_latest_result_summaries(ctx.project_id, chip_id, task, "qubit")


@router.get(
    "/task-results/qubits/history",
    summary="Get historical qubit task results",
    operation_id="getHistoricalQubitTaskResults",
    response_model=LatestTaskResultResponse,
    response_model_exclude_none=True,
)
def get_historical_qubit_task_results(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    date: Annotated[str, Query(description="Date in YYYYMMDD format")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
    start_at: Annotated[
        datetime | None, Query(description="Inclusive start time lower bound")
    ] = None,
    end_at: Annotated[datetime | None, Query(description="Exclusive end time upper bound")] = None,
) -> LatestTaskResultResponse:
    """Get historical qubit task results for a specific date.

    Retrieves task results from a specific historical date using chip history
    snapshots. Results are filtered to tasks executed within the specified
    day in JST timezone.

    Parameters
    ----------
    chip_id : str
        ID of the chip to fetch results for
    task : str
        Name of the task to fetch results for
    date : str
        Date in YYYYMMDD format (JST timezone)
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    LatestTaskResultResponse
        Historical task results for all qubits, keyed by qubit ID

    Raises
    ------
    ValueError
        If the chip history is not found for the specified date

    """
    logger.debug(
        "Getting historical qubit task results for chip %s, task %s, date %s", chip_id, task, date
    )
    return service.get_historical_results(
        ctx.project_id,
        chip_id,
        task,
        "qubit",
        date,
        start_at=start_at,
        end_at=end_at,
    )


@router.get(
    "/task-results/qubits/{qid}/history",
    summary="Get qubit task history",
    operation_id="getQubitTaskHistory",
    response_model=TaskHistoryResponse,
    response_model_exclude_none=True,
)
def get_qubit_task_history(
    qid: str,
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> TaskHistoryResponse:
    """Get complete task history for a specific qubit.

    Retrieves all historical task results for a specific qubit, sorted by
    end time in descending order. Useful for tracking calibration trends
    over time.

    Parameters
    ----------
    qid : str
        Qubit ID to fetch history for
    chip_id : str
        ID of the chip containing the qubit
    task : str
        Name of the task to fetch history for
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    TaskHistoryResponse
        All historical task results, keyed by task_id

    Raises
    ------
    ValueError
        If the chip is not found for the current project

    """
    logger.debug("Getting qubit task history for chip %s, qid %s, task %s", chip_id, qid, task)
    return service.get_history(ctx.project_id, chip_id, task, qid)


# Coupling Task Results


@router.get(
    "/task-results/couplings/latest",
    summary="Get latest coupling task results",
    operation_id="getLatestCouplingTaskResults",
    response_model=LatestTaskResultResponse,
    response_model_exclude_none=True,
)
def get_latest_coupling_task_results(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> LatestTaskResultResponse:
    """Get the latest coupling task results for all couplings on a chip.

    Retrieves the most recent task result for each coupling (qubit pair) on
    the specified chip. Results include fidelity threshold status based on
    Bell state fidelity.

    Parameters
    ----------
    chip_id : str
        ID of the chip to fetch results for
    task : str
        Name of the task to fetch results for
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    LatestTaskResultResponse
        Task results for all couplings, keyed by coupling ID (e.g., "0-1")

    Raises
    ------
    ValueError
        If the chip is not found for the current project

    """
    logger.debug(
        "Getting latest coupling task results for chip %s, task %s, project: %s",
        chip_id,
        task,
        ctx.project_id,
    )
    return service.get_latest_results(ctx.project_id, chip_id, task, "coupling")


@router.get(
    "/task-results/couplings/latest/summary",
    summary="Get latest coupling task result summaries",
    operation_id="getLatestCouplingTaskResultSummaries",
    response_model=LatestTaskResultSummaryResponse,
    response_model_exclude_none=True,
)
def get_latest_coupling_task_result_summaries(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> LatestTaskResultSummaryResponse:
    """Get the latest task result of every coupling on a chip, as summaries.

    Selects the same results as `/task-results/couplings/latest` but leaves out parameters,
    notes, and artifact paths. Results are keyed by coupling ID (such as "0-1"); a coupling without a
    result has a placeholder with status `pending`.
    """
    return service.get_latest_result_summaries(ctx.project_id, chip_id, task, "coupling")


@router.get(
    "/task-results/couplings/history",
    summary="Get historical coupling task results",
    operation_id="getHistoricalCouplingTaskResults",
    response_model=LatestTaskResultResponse,
    response_model_exclude_none=True,
)
def get_historical_coupling_task_results(
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    date: Annotated[str, Query(description="Date in YYYYMMDD format")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
    start_at: Annotated[
        datetime | None, Query(description="Inclusive start time lower bound")
    ] = None,
    end_at: Annotated[datetime | None, Query(description="Exclusive end time upper bound")] = None,
) -> LatestTaskResultResponse:
    """Get historical coupling task results for a specific date.

    Retrieves task results from a specific historical date using chip history
    snapshots. Results are filtered to tasks executed within the specified
    day in JST timezone.

    Parameters
    ----------
    chip_id : str
        ID of the chip to fetch results for
    task : str
        Name of the task to fetch results for
    date : str
        Date in YYYYMMDD format (JST timezone)
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    LatestTaskResultResponse
        Historical task results for all couplings, keyed by coupling ID

    Raises
    ------
    ValueError
        If the chip history is not found for the specified date

    """
    logger.debug(
        "Getting historical coupling task results for chip %s, task %s, date %s",
        chip_id,
        task,
        date,
    )
    return service.get_historical_results(
        ctx.project_id,
        chip_id,
        task,
        "coupling",
        date,
        start_at=start_at,
        end_at=end_at,
    )


@router.get(
    "/task-results/couplings/{coupling_id}/history",
    summary="Get coupling task history",
    operation_id="getCouplingTaskHistory",
    response_model=TaskHistoryResponse,
    response_model_exclude_none=True,
)
def get_coupling_task_history(
    coupling_id: str,
    chip_id: Annotated[str, Query(description="Chip ID")],
    task: Annotated[str, Query(description="Task name")],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> TaskHistoryResponse:
    """Get complete task history for a specific coupling.

    Retrieves all historical task results for a specific coupling (qubit pair),
    sorted by end time in descending order. Useful for tracking two-qubit
    calibration trends over time.

    Parameters
    ----------
    coupling_id : str
        Coupling ID to fetch history for (e.g., "0-1")
    chip_id : str
        ID of the chip containing the coupling
    task : str
        Name of the task to fetch history for
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service

    Returns
    -------
    TaskHistoryResponse
        All historical task results, keyed by task_id

    Raises
    ------
    ValueError
        If the chip is not found for the current project

    """
    logger.debug(
        "Getting coupling task history for chip %s, coupling %s, task %s",
        chip_id,
        coupling_id,
        task,
    )
    return service.get_history(ctx.project_id, chip_id, task, coupling_id)


# Time Series


@router.get(
    "/task-results/timeseries",
    summary="Get timeseries task results by tag and parameter",
    response_model=TimeSeriesData,
    operation_id="getTimeseriesTaskResults",
)
def get_timeseries_task_results(
    params: Annotated[TimeSeriesTaskResultParams, Query()],
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
) -> TimeSeriesData:
    """Get timeseries task results filtered by tag and parameter.

    Retrieves time series data for calibration parameters, optionally filtered
    to a specific qubit. Useful for plotting parameter trends over time.

    Parameters
    ----------
    chip_id : str
        ID of the chip to fetch results for
    tag : str
        Tag to filter tasks by (e.g., calibration category)
    parameter : str
        Name of the output parameter to retrieve
    start_at : str
        Start time in ISO format for the time range
    end_at : str
        End time in ISO format for the time range
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service
    qid : str | None
        Optional qubit ID to filter results to a specific qubit

    Returns
    -------
    TimeSeriesData
        Time series data keyed by qubit ID, each containing a list of
        parameter values with timestamps

    """
    logger.debug(
        "Getting timeseries task results for chip %s, tag %s, parameter %s, qid %s",
        params.chip_id,
        params.tag,
        params.parameter,
        params.qid,
    )
    return service.get_timeseries(
        params.chip_id,
        params.tag,
        params.parameter,
        ctx.project_id,
        params.qid,
        params.start_at,
        params.end_at,
    )


# Single-Task Re-execution


@router.post(
    "/task-results/{task_id}/re-execute",
    response_model=ExecuteFlowResponse,
    summary="Re-execute a single task from its task result",
    operation_id="reExecuteTaskResult",
)
async def re_execute_task_result(
    task_id: str,
    ctx: EditorProjectContextDep,
    service: TaskResultServiceDep,
    flow_service: FlowServiceDep,
    task_file_service: TaskFileServiceDep,
    sessions: CalibrationSessionServiceDep,
    parameter_overrides: Annotated[
        dict[str, dict[str, Any]] | None,
        Body(
            description="Optional parameter overrides: {run: {...}, input: {...}}",
            embed=True,
        ),
    ] = None,
    update_params: Annotated[
        bool,
        Body(
            description="Update backend parameters (e.g. qubex YAML) after execution",
            embed=True,
        ),
    ] = True,
    reconfigure: Annotated[
        bool,
        Body(
            description="Run Configure (system_manager load + push) before executing the task",
            embed=True,
        ),
    ] = False,
    calibration_session_id: Annotated[
        str | None,
        Body(
            description=(
                "Add the run to this calibration session (open, on the task's chip, created "
                "by the signed-in user); otherwise the request is refused before anything "
                "starts. Without it, the run joins an automatic session created for it."
            ),
            embed=True,
            min_length=1,
            max_length=200,
        ),
    ] = None,
    idempotency_key: Annotated[
        str | None,
        Body(
            description=(
                "A retry with the same key and request returns the recorded run instead of "
                "starting another. Without a key, every request starts a new run."
            ),
            embed=True,
            min_length=1,
            max_length=128,
        ),
    ] = None,
) -> ExecuteFlowResponse:
    """Re-execute a single task using the system single-task-executor deployment.

    Looks up the TaskResultHistoryDocument to extract task_name, qid, chip_id,
    execution_id, and tags, then delegates to FlowService to create a Prefect
    flow run via the system deployment.

    Parameters
    ----------
    task_id : str
        The task result ID to re-execute
    ctx : ProjectContext
        Project context with user and project information
    service : TaskResultService
        Injected task result service
    flow_service : FlowService
        Injected flow service

    Returns
    -------
    ExecuteFlowResponse
        Execution result with IDs and URLs

    """
    from starlette.exceptions import HTTPException

    doc = await asyncio.to_thread(service.find_task_result, ctx.project_id, task_id)

    if doc is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task result '{task_id}' not found",
        )

    # Verify the requesting user owns the source task result.
    if doc.username != ctx.user.username:
        raise HTTPException(
            status_code=403,
            detail="You can only re-execute your own task results",
        )

    default_run_parameters = _reexecution_run_parameters(doc, parameter_overrides)
    # Reads and parses the task definition from disk, so keep it off the event loop.
    parameter_overrides = await asyncio.to_thread(
        _validated_reexecution_overrides, task_file_service, doc.name, parameter_overrides
    )

    async def dispatch(_: object, identity: RunIdentity | None) -> ExecuteFlowResponse:
        return await flow_service.execute_single_task_from_snapshot(
            task_name=doc.name,
            qid=doc.qid,
            chip_id=doc.chip_id,
            source_execution_id=doc.execution_id,
            username=ctx.user.username,
            project_id=ctx.project_id,
            tags=doc.tags,
            source_task_id=task_id,
            parameter_overrides=parameter_overrides,
            default_run_parameters=default_run_parameters,
            update_params=update_params,
            reconfigure=reconfigure,
            calibration_run=identity,
        )

    return await launch_run(
        sessions,
        project_id=ctx.project_id,
        username=ctx.user.username,
        chip_id=doc.chip_id,
        kind=RunKind.TASK,
        run_name=f"{doc.name} on {doc.qid}",
        request={
            "source_task_id": task_id,
            "parameter_overrides": parameter_overrides,
            "default_run_parameters": default_run_parameters,
            "update_params": update_params,
            "reconfigure": reconfigure,
        },
        calibration_session_id=calibration_session_id,
        idempotency_key=idempotency_key,
        validate=lambda: None,
        dispatch=dispatch,
        # The single-task run claims only its qubit's hardware.
        preflight=lambda _: flow_service.ensure_hardware_available(
            project_id=ctx.project_id,
            chip_id=doc.chip_id,
            parameters={"qid": doc.qid},
            workflow=False,
        ),
    )


# Exclusion


@router.post(
    "/task-results/{task_id}/exclude",
    response_model=TaskResultExcludeResponse,
    summary="Toggle exclusion of a task result from metrics aggregations",
    operation_id="setTaskResultExcluded",
)
def set_task_result_excluded(
    task_id: str,
    body: TaskResultExcludeRequest,
    ctx: EditorProjectContextDep,
    service: TaskResultServiceDep,
) -> TaskResultExcludeResponse:
    """Toggle the excluded flag on a task result.

    Excluded measurements are skipped when aggregating metrics for the
    dashboard / metrics screens. Raw data is preserved.
    """
    from starlette.exceptions import HTTPException

    doc = service.set_excluded(
        ctx.project_id,
        task_id,
        excluded=body.excluded,
        reason=body.reason,
        user_id=ctx.user.user_id,
        username=ctx.user.username,
    )

    if doc is None:
        raise HTTPException(
            status_code=404,
            detail=f"Task result '{task_id}' not found",
        )

    return TaskResultExcludeResponse(
        task_id=doc.task_id,
        excluded=doc.excluded,
        excluded_reason=doc.excluded_reason,
        excluded_by_user_id=doc.excluded_by_user_id,
        excluded_by=doc.excluded_by,
        excluded_at=doc.excluded_at,
    )


# Figures


@router.get(
    "/task-results/{task_id}/figures/{figure_index}",
    summary="Get a figure of a task result",
    operation_id="getTaskResultFigure",
    response_class=Response,
    responses={
        200: {
            "description": "The figure at the requested size",
            "content": {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in ("image/webp", "image/png", "image/jpeg", "image/svg+xml")
            },
        },
        304: {"description": "The figure still matches If-None-Match"},
        404: {"model": Detail},
    },
)
def get_task_result_figure(
    task_id: str,
    figure_index: int,
    ctx: ProjectContextDep,
    service: TaskResultServiceDep,
    variant: Annotated[
        FigureVariant,
        Query(
            description=(
                "Size to return: thumbnail fits 192x144 pixels, preview fits 840x630, and "
                "full is the stored file. An SVG is always returned as stored."
            )
        ),
    ] = "thumbnail",
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> Response:
    """Get one figure of a task result in the current project.

    ``figure_index`` counts from 0 up to the ``figure_count`` of the task result list.
    """
    figure = service.get_figure(ctx.project_id, task_id, figure_index)
    headers = figure.response_headers(variant)
    if etag_matches(if_none_match, figure.etag(variant)):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    rendered = render_figure(figure, variant)
    return Response(content=rendered.content, media_type=rendered.media_type, headers=headers)


@router.post(
    "/task-results/figures/download",
    summary="Download multiple figures as a ZIP file",
    operation_id="downloadFiguresAsZip",
    response_class=FileResponse,
    responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
def download_figures_as_zip(
    body: DownloadFiguresAsZipRequest,
    ctx: ProjectContextDep,
) -> FileResponse:
    """Download multiple calibration figures as a ZIP file.

    Creates a ZIP archive on temporary storage and serves it without retaining
    the completed archive in API worker memory.

    Parameters
    ----------
    body.paths : list[str]
        Paths of the calibration figures as the task results list them
    body.filename : str
        Filename for the ZIP archive (default: "figures.zip")

    Returns
    -------
    FileResponse
        ZIP archive streamed from a temporary file

    Raises
    ------
    HTTPException
        400 if no paths are provided or if any path does not exist

    """
    archive_path, safe_filename = TaskResultService.create_figures_zip(body.paths, body.filename)

    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=safe_filename,
        background=BackgroundTask(archive_path.unlink, missing_ok=True),
    )
