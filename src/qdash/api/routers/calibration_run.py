"""Declarative calibration runs: catalog, validation, plans, and execution."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from qdash.api.dependencies import get_calibration_plan_service, get_calibration_run_service
from qdash.api.dependencies.aliases import CalibrationSessionServiceDep, FlowServiceDep
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.calibration_run import (
    CalibrationCatalogResponse,
    CalibrationPlanResponse,
    CalibrationPlanUnprocessableResponse,
    CreateCalibrationPlanRequest,
    ExecuteCalibrationPlanRequest,
    ExecuteCalibrationRunResponse,
    ExecuteCalibrationSpecRequest,
    ValidateCalibrationSpecRequest,
    ValidateCalibrationSpecResponse,
)
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.services.calibration_plan_service import (
    CalibrationPlanService,
    ValidatedPlan,
)
from qdash.api.services.calibration_run_service import CalibrationRunService
from qdash.api.services.flow import FlowService
from qdash.api.services.run_launch import record_run_launch
from qdash.api.services.run_ledger import (
    RecordedPlan,
    plan_request_hash,
    spec_request_hash,
)
from qdash.api.services.run_ledger.ledger import RunLedger
from qdash.datamodel.run import RunIdentity, RunKind

router = APIRouter(prefix="/calibration-runs")

# The stored-plan endpoints answer 422 with three shapes of ``detail``; see the model.
_PLAN_UNPROCESSABLE: dict[int | str, dict[str, Any]] = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": CalibrationPlanUnprocessableResponse,
        "description": (
            "The request body does not match its schema (detail is a list), the spec is not "
            "valid or its targets cannot be resolved (detail.problems), or the request does "
            "not match the plan (detail is a message)."
        ),
    }
}


@router.get(
    "/catalog",
    response_model=CalibrationCatalogResponse,
    summary="Step types, tasks, and spec schema for writing a calibration spec",
    operation_id="getCalibrationCatalog",
)
def get_calibration_catalog(
    ctx: ProjectContextDep,
    service: Annotated[CalibrationRunService, Depends(get_calibration_run_service)],
    backend_name: Annotated[str | None, Query()] = None,
) -> CalibrationCatalogResponse:
    """Everything an agent needs to compose a spec: step types with their
    dependencies and default tasks, the backend's tasks by type, and the JSON
    schema of the spec."""
    return service.catalog(ctx.project_id, backend_name)


@router.post(
    "/validate",
    response_model=ValidateCalibrationSpecResponse,
    summary="Check a calibration spec without running it",
    operation_id="validateCalibrationSpec",
)
def validate_calibration_spec(
    request: ValidateCalibrationSpecRequest,
    ctx: ProjectContextDep,
    service: Annotated[CalibrationRunService, Depends(get_calibration_run_service)],
) -> ValidateCalibrationSpecResponse:
    """Dry run: reports every problem with a path into the spec, and the
    resolved steps and tasks when it would run."""
    return service.validate(
        project_id=ctx.project_id,
        chip_id=request.chip_id,
        spec=request.spec,
        backend_name=request.backend_name,
    )


@router.post(
    "/execute",
    response_model=ExecuteCalibrationRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Validate and run a calibration spec",
    operation_id="executeCalibrationSpec",
)
async def execute_calibration_spec(
    request: ExecuteCalibrationSpecRequest,
    ctx: EditorProjectContextDep,
    service: Annotated[CalibrationRunService, Depends(get_calibration_run_service)],
    flows: FlowServiceDep,
    sessions: CalibrationSessionServiceDep,
) -> ExecuteCalibrationRunResponse:
    """Dispatch one calibration run. Each step the worker reaches creates an execution.

    An invalid spec returns 422 with the same problems as /validate.

    The run is recorded before it is launched. It joins ``calibration_session_id``
    when given; otherwise QDash creates an automatic calibration session.
    ``idempotency_key`` makes a retry return the
    recorded run instead of starting another."""

    def validate() -> ValidateCalibrationSpecResponse:
        result = service.validate(
            project_id=ctx.project_id,
            chip_id=request.chip_id,
            spec=request.spec,
            backend_name=request.backend_name,
        )
        if not result.valid or result.spec is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "message": "calibration spec is not valid",
                    "problems": [problem.model_dump() for problem in result.problems],
                },
            )
        return result

    async def dispatch(
        result: ValidateCalibrationSpecResponse, identity: RunIdentity | None
    ) -> ExecuteFlowResponse:
        if result.spec is None:
            raise RuntimeError("validate() accepted a request without a normalized spec")
        dispatched = await flows.execute_calibration_spec(
            spec=result.spec,
            chip_id=request.chip_id,
            username=ctx.user.username,
            project_id=ctx.project_id,
            backend_name=result.backend_name,
            calibration_run=identity,
        )
        # Only what the caller reported, stored as reported; it never decides anything here.
        await asyncio.to_thread(
            record_run_launch,
            project_id=ctx.project_id,
            chip_id=request.chip_id,
            username=ctx.user.username,
            dispatched=dispatched,
            reported_origin=request.reported_origin,
        )
        return dispatched

    def response(
        result: ValidateCalibrationSpecResponse, dispatched: ExecuteFlowResponse
    ) -> dict[str, Any]:
        return ExecuteCalibrationRunResponse(
            **dispatched.model_dump(),
            steps=result.steps,
            targets=result.targets,
        ).model_dump(mode="json")

    recorded = await RunLedger(sessions).launch(
        project_id=ctx.project_id,
        username=ctx.user.username,
        chip_id=request.chip_id,
        kind=RunKind.SPEC,
        run_name=str(request.spec.get("name") or ""),
        request_hash=spec_request_hash(
            request.chip_id, request.spec, request.backend_name, request.decision_id
        ),
        calibration_session_id=request.calibration_session_id,
        idempotency_key=request.idempotency_key,
        validate=validate,
        dispatch=dispatch,
        response=response,
        recorded_spec=lambda result: result.spec or request.spec,
        backend_name=request.backend_name,
        reported_origin=request.reported_origin,
        decision_id=request.decision_id,
        # A calibration run claims the whole chip; refuse it before anything is recorded.
        preflight=lambda _: flows.ensure_hardware_available(
            project_id=ctx.project_id,
            chip_id=request.chip_id,
            parameters={},
            workflow=True,
        ),
    )
    return ExecuteCalibrationRunResponse.model_validate(
        {
            **recorded.response,
            "calibration_session_id": recorded.calibration_session_id,
            "calibration_run_id": recorded.run_id,
            # The request hash includes the decision, so a replay carries the same link.
            "decision_id": request.decision_id,
            "replayed": recorded.replayed,
        }
    )


@router.post(
    "/plans",
    response_model=CalibrationPlanResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_PLAN_UNPROCESSABLE,
    summary="Store a validated calibration spec as a plan to approve by reference",
    operation_id="createCalibrationPlan",
)
def create_calibration_plan(
    request: CreateCalibrationPlanRequest,
    ctx: EditorProjectContextDep,
    plans: Annotated[CalibrationPlanService, Depends(get_calibration_plan_service)],
) -> CalibrationPlanResponse:
    """Validate the spec and store it, with its review content and review digest.

    A plan is a proposal: it starts no run, reserves no hardware, joins no calibration
    session, and grants nothing. Default task lists are written into the stored spec and
    MUX targets are expanded, so what is reviewed is what runs. The spec is then validated as
    /validate does, so an invalid spec returns 422 with ``detail.problems`` and stores
    nothing; because the written-out default tasks are checked too (for example that the
    backend provides each one), a spec that omits ``tasks`` can be refused here although
    /validate accepts it. Targets that cannot be expanded, or a MUX of the chip topology
    without wiring, are refused too. The plan expires after 24 hours and is never renewed.
    ``idempotency_key`` names this creation while the plan is stored (until seven days after
    it expires): repeating it returns the same plan (409 for another request, 410 once it
    expired). Once the plan is deleted, the same key creates a new plan with a new ID that
    needs its own approval; the old plan is never revived."""
    return plans.create(
        project_id=ctx.project_id,
        username=ctx.user.username,
        chip_id=request.chip_id,
        spec=request.spec,
        backend_name=request.backend_name,
        idempotency_key=request.idempotency_key,
    )


@router.get(
    "/plans/{plan_id}",
    response_model=CalibrationPlanResponse,
    summary="Read a stored calibration plan",
    operation_id="getCalibrationPlan",
)
def get_calibration_plan(
    plan_id: str,
    ctx: EditorProjectContextDep,
    plans: Annotated[CalibrationPlanService, Depends(get_calibration_plan_service)],
) -> CalibrationPlanResponse:
    """The plan with its review content; ``expired`` says whether it can still run. Only
    its creator reads it: another user's plan, or one of another project, is not found."""
    return plans.get(project_id=ctx.project_id, username=ctx.user.username, plan_id=plan_id)


async def _require_plan_deployment(flows: FlowService, backend_name: str | None) -> None:
    """Refuse a stored plan's run while no deployment accepts an approved plan."""
    await flows.approved_plan_deployment(backend_name)


@router.post(
    "/plans/{plan_id}/execute",
    response_model=ExecuteCalibrationRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_PLAN_UNPROCESSABLE,
    summary="Run a stored calibration plan exactly as it was approved",
    operation_id="executeCalibrationPlan",
)
async def execute_calibration_plan(
    plan_id: str,
    request: ExecuteCalibrationPlanRequest,
    ctx: EditorProjectContextDep,
    plans: Annotated[CalibrationPlanService, Depends(get_calibration_plan_service)],
    flows: FlowServiceDep,
    sessions: CalibrationSessionServiceDep,
) -> ExecuteCalibrationRunResponse:
    """Dispatch the plan's spec as one calibration run, recorded like /execute.

    A retry with the same ``idempotency_key`` and request returns the recorded run first,
    even after the plan expired or was deleted. Otherwise the plan is read again and must be
    the user's, unexpired, for ``chip_id`` (and ``backend_name`` when given), and have
    ``expected_review_digest``; its spec is validated again, and its review content resolved
    now must still have that digest. Then the hardware, session, and decision checks of
    /execute apply. The worker receives the approved review content and refuses to measure
    when what it would run differs."""

    def validate() -> ValidatedPlan:
        return plans.for_execution(
            project_id=ctx.project_id,
            username=ctx.user.username,
            plan_id=plan_id,
            chip_id=request.chip_id,
            backend_name=request.backend_name,
            expected_review_digest=request.expected_review_digest,
        )

    async def dispatch(plan: ValidatedPlan, identity: RunIdentity | None) -> ExecuteFlowResponse:
        dispatched = await flows.execute_calibration_spec(
            spec=plan.spec,
            chip_id=request.chip_id,
            username=ctx.user.username,
            project_id=ctx.project_id,
            backend_name=plan.backend_name,
            calibration_run=identity,
            approved_plan={
                "plan_id": plan.doc.plan_id,
                "review_digest": plan.doc.review_digest,
                "review": plan.review,
            },
        )
        await asyncio.to_thread(
            record_run_launch,
            project_id=ctx.project_id,
            chip_id=request.chip_id,
            username=ctx.user.username,
            dispatched=dispatched,
            reported_origin=request.reported_origin,
        )
        return dispatched

    def response(plan: ValidatedPlan, dispatched: ExecuteFlowResponse) -> dict[str, Any]:
        return ExecuteCalibrationRunResponse(
            **dispatched.model_dump(),
            steps=plan.steps,
            targets=plan.targets,
            plan_id=plan.doc.plan_id,
            review_digest=plan.doc.review_digest,
        ).model_dump(mode="json")

    recorded = await RunLedger(sessions).launch(
        project_id=ctx.project_id,
        username=ctx.user.username,
        chip_id=request.chip_id,
        kind=RunKind.SPEC,
        # Named from the validated plan only when a dispatch starts: a recorded run is
        # replayed without reading the plan at all.
        run_name=lambda plan: str(plan.spec.get("name") or ""),
        request_hash=plan_request_hash(
            plan_id,
            request.expected_review_digest,
            request.chip_id,
            request.backend_name,
            request.decision_id,
        ),
        calibration_session_id=request.calibration_session_id,
        idempotency_key=request.idempotency_key,
        validate=validate,
        dispatch=dispatch,
        response=response,
        recorded_spec=lambda plan: plan.spec,
        recorded_plan=lambda plan: RecordedPlan(
            plan_id=plan.doc.plan_id, review_digest=plan.doc.review_digest, review=plan.review
        ),
        backend_name=request.backend_name,
        reported_origin=request.reported_origin,
        decision_id=request.decision_id,
        preflight=lambda _: flows.ensure_hardware_available(
            project_id=ctx.project_id,
            chip_id=request.chip_id,
            parameters={},
            workflow=True,
        ),
        # Before anything is recorded or reserved: a calibration run deployment that does not accept
        # an approved plan refuses the run (503). Dispatch resolves and checks it again.
        async_preflight=lambda plan: _require_plan_deployment(flows, plan.backend_name),
    )
    return ExecuteCalibrationRunResponse.model_validate(
        {
            **recorded.response,
            "calibration_session_id": recorded.calibration_session_id,
            "calibration_run_id": recorded.run_id,
            "decision_id": request.decision_id,
            "replayed": recorded.replayed,
        }
    )
