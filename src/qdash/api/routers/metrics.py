"""Metrics API router for chip calibration metrics visualization."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse

from qdash.api.dependencies import get_metrics_service
from qdash.api.dependencies.concurrency import HeavyRenderSlot
from qdash.api.lib.cache_control import STATIC_CONFIG_CACHE_CONTROL
from qdash.api.lib.project import ProjectContextDep
from qdash.api.schemas.error import Detail, OperationErrorDetail
from qdash.api.schemas.metrics import (
    ChipMetricsResponse,
    MetricSeriesResponse,
    QubitMetricHistoryResponse,
)
from qdash.api.services.metrics_service import MetricsService
from qdash.common.config.metrics import MetricsConfig, load_metrics_config

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/config", summary="Get metrics configuration", operation_id="getMetricsConfig")
def get_metrics_config(response: Response) -> MetricsConfig:
    """Get metrics metadata configuration for visualization.

    Retrieves the metrics configuration loaded from YAML, including display
    metadata for all qubit and coupling metrics used in the dashboard.

    Returns
    -------
    MetricsConfig
        Metrics configuration including:
        - qubit_metrics: Metadata for single-qubit metrics (frequency, T1, T2, fidelities)
        - coupling_metrics: Metadata for two-qubit coupling metrics (ZX90, Bell state)
        - color_scale: Color scale configuration for heatmap visualization

    """
    response.headers["Cache-Control"] = STATIC_CONFIG_CACHE_CONTROL
    return load_metrics_config()


@router.get(
    "/chips/{chip_id}/metrics",
    response_model=ChipMetricsResponse,
    operation_id="getChipMetrics",
    responses={
        400: {"model": Detail, "description": "The date range is invalid"},
        404: {"model": Detail, "description": "The chip is not found"},
        500: {"model": OperationErrorDetail, "description": "The metrics could not be queried"},
    },
)
def get_chip_metrics(
    chip_id: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    within_hours: Annotated[
        int | None, Query(description="Filter to data within N hours (e.g., 24)")
    ] = None,
    selection_mode: Annotated[
        Literal["latest", "best", "average"],
        Query(
            description=(
                "Selection mode: 'latest' for most recent, "
                "'best' for optimal, 'average' for mean values"
            )
        ),
    ] = "latest",
    start_at: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive absolute lower bound on task start time (ISO8601 or date). "
                "Takes precedence over within_hours for the lower bound."
            )
        ),
    ] = None,
    end_at: Annotated[
        str | None,
        Query(description="Inclusive absolute upper bound on task start time (ISO8601 or date)."),
    ] = None,
) -> ChipMetricsResponse:
    """Get chip calibration metrics for visualization.

    This endpoint returns calibration metrics for a specific chip from the database, including:
    - Qubit frequency, qubit anharmonicity, T1, T2 echo times
    - Gate fidelities (single-qubit and two-qubit)
    - Readout fidelities

    Args:
    ----
        chip_id: The chip identifier
        ctx: Project context with user and project information
        metrics_service: Injected metrics service
        within_hours: Optional filter to only include data from last N hours (e.g., 24)
        selection_mode: "latest" to get most recent values, "best" to get optimal values
        start_at: Optional absolute lower bound (ISO8601 or date)
        end_at: Optional absolute upper bound (ISO8601 or date)

    Returns:
    -------
        ChipMetricsResponse with all metrics data

    """
    return metrics_service.get_chip_metrics(
        chip_id=chip_id,
        project_id=ctx.project_id,
        username=ctx.user.username,
        within_hours=within_hours,
        selection_mode=selection_mode,
        start_at=start_at,
        end_at=end_at,
    )


@router.get(
    "/chips/{chip_id}/qubits/{qid}/history",
    response_model=QubitMetricHistoryResponse,
    operation_id="getQubitMetricHistory",
)
def get_qubit_metric_history(
    chip_id: str,
    qid: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    metric: Annotated[str, Query(description="Metric name (e.g., t1, qubit_frequency)")],
    limit: Annotated[
        int | None, Query(description="Max number of history items (None for unlimited)", ge=1)
    ] = None,
    within_days: Annotated[int | None, Query(description="Filter to last N days", ge=1)] = 30,
) -> QubitMetricHistoryResponse:
    """Get historical metric data for a specific qubit with task_id for figure display.

    This endpoint queries TaskResultHistoryDocument to retrieve calibration
    history for a specific metric, including multiple executions on the same day.
    Each history item includes task_id for displaying calibration figures.

    Args:
    ----
        chip_id: The chip identifier
        qid: The qubit identifier (e.g., "0", "Q00")
        ctx: Project context with user and project information
        metrics_service: Injected metrics service
        metric: Metric name to retrieve history for
        limit: Maximum number of history items (None for unlimited within time range)
        within_days: Optional filter to only include data from last N days

    Returns:
    -------
        QubitMetricHistoryResponse with historical metric data and task_ids

    """
    return metrics_service.get_metric_history(
        chip_id=chip_id,
        qid=qid,
        project_id=ctx.project_id,
        username=ctx.user.username,
        metric=metric,
        entity_type="qubit",
        limit=limit,
        within_days=within_days,
    )


@router.get(
    "/chips/{chip_id}/couplings/{coupling_id}/history",
    response_model=QubitMetricHistoryResponse,
    operation_id="getCouplingMetricHistory",
)
def get_coupling_metric_history(
    chip_id: str,
    coupling_id: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    metric: Annotated[
        str, Query(description="Metric name (e.g., zx90_gate_fidelity, bell_state_fidelity)")
    ],
    limit: Annotated[
        int | None, Query(description="Max number of history items (None for unlimited)", ge=1)
    ] = None,
    within_days: Annotated[int | None, Query(description="Filter to last N days", ge=1)] = 30,
) -> QubitMetricHistoryResponse:
    """Get historical metric data for a specific coupling with task_id for figure display.

    This endpoint queries TaskResultHistoryDocument to retrieve calibration
    history for a specific coupling metric, including multiple executions on the same day.
    Each history item includes task_id for displaying calibration figures.

    Args:
    ----
        chip_id: The chip identifier
        coupling_id: The coupling identifier (e.g., "0-1", "2-3")
        ctx: Project context with user and project information
        metrics_service: Injected metrics service
        metric: Metric name to retrieve history for
        limit: Maximum number of history items (None for unlimited within time range)
        within_days: Optional filter to only include data from last N days

    Returns:
    -------
        QubitMetricHistoryResponse with historical metric data and task_ids
        (Note: qid field contains coupling_id for coupling metrics)

    """
    return metrics_service.get_metric_history(
        chip_id=chip_id,
        qid=coupling_id,
        project_id=ctx.project_id,
        username=ctx.user.username,
        metric=metric,
        entity_type="coupling",
        limit=limit,
        within_days=within_days,
    )


@router.get(
    "/chips/{chip_id}/qubits/{qid}/series",
    summary="Get a compact qubit metric series",
    response_model=MetricSeriesResponse,
    response_model_exclude_none=True,
    operation_id="getQubitMetricSeries",
)
def get_qubit_metric_series(
    chip_id: str,
    qid: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    metric: Annotated[str, Query(description="Metric name (e.g., t1, qubit_frequency)")],
    limit: Annotated[
        int | None, Query(description="Max number of task results read (None for unlimited)", ge=1)
    ] = None,
    within_days: Annotated[int | None, Query(description="Filter to last N days", ge=1)] = 30,
) -> MetricSeriesResponse:
    """Get the chart points of one metric for a qubit, newest first.

    Returns the same points as `/chips/{chip_id}/qubits/{qid}/history` with the value,
    its unit and uncertainty, the source task and execution, and the exclusion state, but
    without task parameters.
    """
    return metrics_service.get_metric_series(
        chip_id=chip_id,
        qid=qid,
        project_id=ctx.project_id,
        username=ctx.user.username,
        metric=metric,
        entity_type="qubit",
        limit=limit,
        within_days=within_days,
    )


@router.get(
    "/chips/{chip_id}/couplings/{coupling_id}/series",
    summary="Get a compact coupling metric series",
    response_model=MetricSeriesResponse,
    response_model_exclude_none=True,
    operation_id="getCouplingMetricSeries",
)
def get_coupling_metric_series(
    chip_id: str,
    coupling_id: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    metric: Annotated[str, Query(description="Metric name (e.g., zx90_gate_fidelity)")],
    limit: Annotated[
        int | None, Query(description="Max number of task results read (None for unlimited)", ge=1)
    ] = None,
    within_days: Annotated[int | None, Query(description="Filter to last N days", ge=1)] = 30,
) -> MetricSeriesResponse:
    """Get the chart points of one metric for a coupling, newest first.

    Returns the same points as `/chips/{chip_id}/couplings/{coupling_id}/history` with the value,
    its unit and uncertainty, the source task and execution, and the exclusion state, but
    without task parameters. The `qid` field holds the coupling ID.
    """
    return metrics_service.get_metric_series(
        chip_id=chip_id,
        qid=coupling_id,
        project_id=ctx.project_id,
        username=ctx.user.username,
        metric=metric,
        entity_type="coupling",
        limit=limit,
        within_days=within_days,
    )


@router.post(
    "/chips/{chip_id}/metrics/pdf",
    summary="Download metrics as PDF report",
    operation_id="downloadMetricsPdf",
    responses={
        200: {
            "content": {"application/pdf": {}},
            "description": "PDF report file",
        },
        400: {"model": Detail, "description": "The date range is invalid"},
        404: {"model": Detail, "description": "The chip is not found"},
        500: {
            "model": OperationErrorDetail,
            "description": "The metrics could not be queried or the report could not be generated",
        },
    },
)
def download_metrics_pdf(
    chip_id: str,
    ctx: ProjectContextDep,
    metrics_service: Annotated[MetricsService, Depends(get_metrics_service)],
    _render_slot: HeavyRenderSlot,
    within_hours: Annotated[int | None, Query(description="Filter to data within N hours")] = None,
    selection_mode: Annotated[
        Literal["latest", "best", "average"],
        Query(description="Selection mode: 'latest', 'best', or 'average'"),
    ] = "latest",
    start_at: Annotated[
        str | None,
        Query(description="Inclusive absolute lower bound on task start time (ISO8601 or date)."),
    ] = None,
    end_at: Annotated[
        str | None,
        Query(description="Inclusive absolute upper bound on task start time (ISO8601 or date)."),
    ] = None,
) -> StreamingResponse:
    """Download chip metrics as a PDF report.

    Generates a comprehensive PDF report containing:
    - Cover page with chip information and report metadata
    - Heatmap visualizations for each metric
    - Statistics for each metric (coverage, average, min, max, std dev)

    The report includes all qubit metrics (8 types) and coupling metrics (3 types)
    that have data available.

    Args:
        chip_id: Chip identifier
        within_hours: Optional time filter in hours
        selection_mode: "latest" for most recent values, "best" for optimal values
        start_at: Optional absolute lower bound (ISO8601 or date)
        end_at: Optional absolute upper bound (ISO8601 or date)
    """
    pdf_buffer, filename, _ = metrics_service.generate_metrics_pdf(
        chip_id=chip_id,
        project_id=ctx.project_id,
        username=ctx.user.username,
        within_hours=within_hours,
        selection_mode=selection_mode,
        start_at=start_at,
        end_at=end_at,
    )

    return StreamingResponse(
        pdf_buffer,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
