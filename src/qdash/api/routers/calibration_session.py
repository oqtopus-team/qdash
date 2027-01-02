"""HTTP endpoints for calibration sessions: one objective and the runs started for it."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query, Response, status

from qdash.api.dependencies.aliases import (
    CalibrationSessionAuditServiceDep,
    CalibrationSessionServiceDep,
    RunTriageServiceDep,
)
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.calibration_session import (
    CalibrationDecisionResponse,
    CalibrationRunStateResponse,
    CalibrationSessionAuditResponse,
    CalibrationSessionDetailResponse,
    CalibrationSessionListParams,
    CalibrationSessionResponse,
    CloseCalibrationSessionRequest,
    CreateCalibrationSessionRequest,
    ListCalibrationDecisionsResponse,
    ListCalibrationSessionsResponse,
    RecordCalibrationDecisionRequest,
)
from qdash.api.schemas.error import Detail
from qdash.api.services.audit_timeline import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageState

router = APIRouter(prefix="/calibration-sessions")
logger = logging.getLogger("uvicorn.app")


@router.post(
    "",
    response_model=CalibrationSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a calibration session",
    operation_id="createCalibrationSession",
)
def create_calibration_session(
    body: CreateCalibrationSessionRequest,
    ctx: EditorProjectContextDep,
    service: CalibrationSessionServiceDep,
) -> CalibrationSessionResponse:
    """Record one calibration objective on a chip.

    Runs (saved workflows, calibration runs, tasks) and agent sessions started with its ID are grouped
    under it. A run started without one gets an automatic session instead. It grants no
    operation: each run is still approved, gated, and locked on its own.
    """
    return service.create(project_id=ctx.project_id, username=ctx.user.username, body=body)


@router.get(
    "",
    response_model=ListCalibrationSessionsResponse,
    summary="List calibration sessions",
    operation_id="listCalibrationSessions",
)
def list_calibration_sessions(
    ctx: ProjectContextDep,
    service: CalibrationSessionServiceDep,
    params: Annotated[CalibrationSessionListParams, Query()],
) -> ListCalibrationSessionsResponse:
    """List the project's calibration sessions, newest first."""
    return service.list_sessions(
        project_id=ctx.project_id,
        chip_id=params.chip_id,
        created_by=ctx.user.username if params.mine else None,
        statuses=params.status,
        origins=params.origin,
        limit=params.limit,
        skip=params.skip,
    )


@router.get(
    "/{calibration_session_id}",
    response_model=CalibrationSessionDetailResponse,
    summary="Get a calibration session with its runs",
    operation_id="getCalibrationSession",
)
def get_calibration_session(
    calibration_session_id: str,
    ctx: ProjectContextDep,
    service: CalibrationSessionServiceDep,
) -> CalibrationSessionDetailResponse:
    """The session, its runs with every step execution, and its agent sessions with
    the executions their actions dispatched."""
    return service.get(project_id=ctx.project_id, calibration_session_id=calibration_session_id)


@router.get(
    "/{calibration_session_id}/runs/{run_id}",
    response_model=CalibrationRunStateResponse,
    summary="Get one run of a calibration session with its flow run state",
    operation_id="getCalibrationSessionRun",
)
def get_calibration_session_run(
    calibration_session_id: str,
    run_id: str,
    ctx: ProjectContextDep,
    service: CalibrationSessionServiceDep,
    include_figures: Annotated[
        bool,
        Query(
            description=(
                "Include the figure paths of every step's tasks in run_progress. When false, "
                "they are not read and each step's figure_paths is empty."
            )
        ),
    ] = True,
) -> CalibrationRunStateResponse:
    """The run with every step execution, found by its ID however many runs the session has.

    ``flow_status`` is the whole flow run's state, read from Prefect in this request; a step
    execution that completed never makes it completed. Prefect being unreadable is
    ``unavailable`` and a flow run Prefect does not report is ``unknown``, never running or
    ended. The read changes nothing: no session is checked or closed.
    """
    return service.get_run(
        project_id=ctx.project_id,
        calibration_session_id=calibration_session_id,
        run_id=run_id,
        include_figures=include_figures,
    )


@router.post(
    "/{calibration_session_id}/runs/{run_id}/triage",
    response_model=RunTriageState,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a post-run Agent triage of an ended run",
    operation_id="triageCalibrationSessionRun",
    responses={
        400: {"model": Detail, "description": "The Agent is disabled or triage is not enabled"},
        404: {"model": Detail, "description": "The run is not in the calibration session"},
        409: {
            "model": Detail,
            "description": (
                "The run cannot be triaged now: its flow run has not ended (Prefect does not "
                "report a terminal state), it ended cancelled or crashed (a stopped run is "
                "not triaged), the triage it was launched with is still pending, or a "
                "triage of it is already evaluating or running"
            ),
        },
    },
)
async def triage_calibration_session_run(
    calibration_session_id: str,
    run_id: str,
    ctx: EditorProjectContextDep,
    triage: RunTriageServiceDep,
    body: Annotated[RunTriageConfig | None, Body()] = None,
) -> RunTriageState:
    """Triage the run's failed and borderline tasks with the Agent, as the signed-in user.

    The run's flow run must have ended (read from Prefect now). The deterministic gate runs
    first, and the Agent chat only for flagged tasks; both run in the background, so the
    response is the triage as started (``evaluating_gate``). Without a body the triage is
    ``triage_only``. A run triaged before is triaged again.
    """
    config = body or RunTriageConfig(enabled=True)
    try:
        return await triage.trigger(
            project_id=ctx.project_id,
            calibration_session_id=calibration_session_id,
            run_id=run_id,
            username=ctx.user.username,
            config=config,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Starting the triage of run %s failed", run_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"The triage of run {run_id} could not be started",
        ) from exc


@router.post(
    "/{calibration_session_id}/close",
    response_model=CalibrationSessionDetailResponse,
    summary="Close a calibration session",
    operation_id="closeCalibrationSession",
)
def close_calibration_session(
    calibration_session_id: str,
    body: CloseCalibrationSessionRequest,
    ctx: EditorProjectContextDep,
    service: CalibrationSessionServiceDep,
) -> CalibrationSessionDetailResponse:
    """End work on the objective; no new run can start in it.

    Refused (409) while a run or agent session in it still runs or waits. Closing
    stops nothing and records no verdict on the objective.
    """
    return service.close(
        project_id=ctx.project_id,
        calibration_session_id=calibration_session_id,
        username=ctx.user.username,
        body=body,
    )


@router.post(
    "/{calibration_session_id}/decisions",
    response_model=CalibrationDecisionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a decision in a calibration session's audit",
    operation_id="recordCalibrationDecision",
)
def record_calibration_decision(
    calibration_session_id: str,
    body: RecordCalibrationDecisionRequest,
    ctx: EditorProjectContextDep,
    audit_service: CalibrationSessionAuditServiceDep,
) -> CalibrationDecisionResponse:
    """Append a decision, as an agent session decision is appended to its audit.

    Only the session's creator records, in any status. Every cited run and decision
    must belong to the session and every cited task result must be on its chip (409 otherwise);
    QDash freezes what its records say about them. ``experiment`` proposes a run, which is then
    started with this decision's ID; ``conclusion`` states a recommendation that must rest on
    the cited evidence of its candidate (422 otherwise). A decision changes no calibration and
    starts nothing. A retry with the same key and request returns the same record.
    """
    return audit_service.record_decision(
        project_id=ctx.project_id,
        calibration_session_id=calibration_session_id,
        username=ctx.user.username,
        body=body,
    )


@router.get(
    "/{calibration_session_id}/decisions",
    response_model=ListCalibrationDecisionsResponse,
    summary="List a calibration session's decisions",
    operation_id="listCalibrationDecisions",
)
def list_calibration_decisions(
    calibration_session_id: str,
    ctx: ProjectContextDep,
    audit_service: CalibrationSessionAuditServiceDep,
) -> ListCalibrationDecisionsResponse:
    """The session's decisions, oldest first, with the runs that carried each out."""
    return audit_service.list_decisions(
        project_id=ctx.project_id, calibration_session_id=calibration_session_id
    )


@router.get(
    "/{calibration_session_id}/audit",
    response_model=CalibrationSessionAuditResponse,
    summary="Read a calibration session's audit timeline",
    operation_id="getCalibrationSessionAudit",
)
def get_calibration_session_audit(
    calibration_session_id: str,
    ctx: ProjectContextDep,
    audit_service: CalibrationSessionAuditServiceDep,
    cursor: Annotated[str | None, Query(max_length=1000)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> CalibrationSessionAuditResponse:
    """The session's chronological audit, a page at a time, with the agent session audit's
    event schema; an admitted agent session's events are included."""
    return audit_service.read_audit(
        project_id=ctx.project_id,
        calibration_session_id=calibration_session_id,
        cursor=cursor,
        limit=limit,
    )


@router.get(
    "/{calibration_session_id}/audit/export",
    response_model=CalibrationSessionAuditResponse,
    summary="Export a calibration session's audit timeline",
    operation_id="exportCalibrationSessionAudit",
)
def export_calibration_session_audit(
    calibration_session_id: str,
    response: Response,
    ctx: ProjectContextDep,
    audit_service: CalibrationSessionAuditServiceDep,
) -> CalibrationSessionAuditResponse:
    """The whole audit as versioned JSON; refused rather than cut short when too long."""
    audit = audit_service.export_audit(
        project_id=ctx.project_id, calibration_session_id=calibration_session_id
    )
    response.headers["Content-Disposition"] = (
        f'attachment; filename="calibration-session-{calibration_session_id}-audit.json"'
    )
    return audit
