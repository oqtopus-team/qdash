"""System flow that runs a declarative calibration spec.

``CalibrationSpec`` (``qdash.datamodel.calibration_spec``) is what
an agent or the UI submits through ``POST /calibration-runs/execute``. The
API validates it; this flow only maps it onto the same Step classes the
templates use and runs them like ``CalibrationSession.run``; a workflow's
``qdash.calibration`` definitions go through the same mapping. Nothing in the spec can
reach code outside that mapping.

Registered on worker startup as the ``system-calibration-run`` deployment
(see ``register_system_flows.py``), so no FlowDocument is needed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, Protocol

from prefect import flow, get_run_logger
from pydantic import Field

from qdash.datamodel.calibration_plan import (
    APPROVED_PLAN_CONTRACT,
    APPROVED_PLAN_CONTRACT_KEY,
    ApprovedCalibrationPlan,
)
from qdash.datamodel.calibration_spec import (
    SPEC_VERSION,
    STEP_CATALOG,
    CalibrationSpec,
    check_spec_version,
    step_id,
)
from qdash.datamodel.step_record import PLAN_RECORDS_TRANSFORMS
from qdash.workflow.service._internal.execution.v2_service_runner import workflow_engine
from qdash.workflow.service._internal.lifecycle import (
    on_flow_cancellation,
    on_flow_crashed,
    on_flow_failure,
)
from qdash.workflow.service._internal.plan_approval import ApprovedPlanCheck, check_dispatched_plan
from qdash.workflow.service._internal.runs import (
    run_calibration,
    run_spec_calibration_with_runtime,
    workflow_settings,
)
from qdash.workflow.service._internal.spec_builder import build_steps, build_targets

# Imported at runtime: Prefect and tests resolve the flow's type hints.
from qdash.workflow.service._internal.types import StepResultsDict  # noqa: TC001
from qdash.workflow.service.context import resolve_calib_context

if TYPE_CHECKING:
    from qdash.workflow.service.steps import Step
    from qdash.workflow.service.targets import Target


class _FlowLogger(Protocol):
    """The logging calls the calibration run flow makes; a Prefect run logger satisfies it."""

    def info(self, msg: str, /, *args: object) -> object: ...

    def warning(self, msg: str, /, *args: object) -> object: ...


class _DispatchedRun(NamedTuple):
    """A dispatched spec resolved into what the run executes and how it is named."""

    spec: CalibrationSpec
    targets: Target
    steps: list[Step]
    # None leaves the run unnamed: each step's execution is then named after the step.
    flow_name: str | None
    tags: list[str]


def spec_note(spec: CalibrationSpec, steps: list[Step]) -> dict[str, Any]:
    """The plan, stored in every execution's note so the API can follow the run.

    Every step the run reaches gets its own execution (see ``CalibrationSession.run``),
    transform steps included; they share ``note.flow_run_id`` and carry ``step_index``.
    This adds the full step list so a reader of any one execution knows what else is
    planned, which steps run hardware, and the spec it came from.
    ``records_transform_steps`` tells readers that a transform without an execution has
    not been reached yet, unlike in runs recorded before transforms had executions.
    """
    return {
        "pipeline": {
            "name": spec.name,
            "spec_version": SPEC_VERSION,
            "spec_digest": spec.plan_digest(),
            PLAN_RECORDS_TRANSFORMS: True,
            "steps": [
                {
                    "index": index,
                    "name": built.name,
                    "step_id": step_id(step),
                    "type": step.type,
                    "kind": STEP_CATALOG[step.type].kind,
                }
                for index, (step, built) in enumerate(zip(spec.steps, steps, strict=True), 1)
            ],
        }
    }


def parse_dispatched_spec(spec: dict[str, Any], logger: _FlowLogger) -> CalibrationSpec:
    """Parse a spec handed to the worker.

    The API only dispatches version 3 specs. A run queued before the upgrade can
    still carry an older spec; it is not converted. The run fails before any
    step starts with
    :class:`~qdash.datamodel.calibration_spec.UnsupportedCalibrationSpecError`,
    which names every change the spec needs.
    """
    try:
        check_spec_version(spec)
    except ValueError:
        logger.warning("Refusing a calibration spec older than version %s", SPEC_VERSION)
        raise
    return CalibrationSpec.model_validate(spec)


def _parse_approved_plan(approved_plan: dict[str, Any] | None) -> ApprovedCalibrationPlan | None:
    if approved_plan is None or len(approved_plan) == 0:
        return None
    return ApprovedCalibrationPlan.model_validate(approved_plan)


def _plan_dispatched_run(
    spec: dict[str, Any],
    *,
    flow_name: str | None,
    tags: list[str] | None,
    logger: _FlowLogger,
) -> _DispatchedRun:
    """Parse the dispatched spec and build the targets and steps it runs."""
    parsed = parse_dispatched_spec(spec, logger)
    run = _DispatchedRun(
        spec=parsed,
        targets=build_targets(parsed),
        steps=build_steps(parsed),
        flow_name=flow_name or parsed.name,
        tags=sorted({*(tags or []), *parsed.tags}),
    )
    logger.info(
        "Calibration run '%s': %s steps, %s task calls per target, targets=%s",
        run.flow_name or "unnamed",
        len(run.steps),
        len(parsed.all_tasks()),
        parsed.targets.model_dump(exclude_none=True),
    )
    return run


def _approve_dispatched_plan(
    approval: ApprovedCalibrationPlan,
    run: _DispatchedRun,
    note: dict[str, Any],
    *,
    chip_id: str,
    backend_name: str,
) -> ApprovedPlanCheck:
    """Refuse a spec that is not the approved one and record the plan in ``note``.

    Raises before anything is reserved or measured.
    """
    check_dispatched_plan(
        approval,
        chip_id=chip_id,
        backend_name=backend_name,
        spec=run.spec.model_dump(mode="json", exclude_none=True),
    )
    note["pipeline"]["plan"] = {
        "plan_id": approval.plan_id,
        "review_digest": approval.review_digest,
    }
    return ApprovedPlanCheck(approval)


@flow(
    name="calibration-run",
    on_cancellation=[on_flow_cancellation],
    on_failure=[on_flow_failure],
    on_crashed=[on_flow_crashed],
)
def calibration_run(
    username: str,
    chip_id: str,
    spec: dict[str, Any],
    project_id: str | None = None,
    flow_name: str | None = None,
    tags: list[str] | None = None,
    backend_name: str | None = None,
    # The schema key tells the API this flow accepts and checks an approved plan; a
    # deployment of a flow without it never receives one.
    approved_plan: Annotated[
        dict[str, Any] | None,
        Field(json_schema_extra={APPROVED_PLAN_CONTRACT_KEY: APPROVED_PLAN_CONTRACT}),
    ] = None,
) -> StepResultsDict:
    """Run one validated calibration spec as a calibration.

    Args:
        username: User the execution is attributed to.
        chip_id: Chip to calibrate.
        spec: ``CalibrationSpec`` as JSON. Re-validated here so a spec
            that bypassed the API is still held to the same shape; a queued
            version 1 spec is converted first (see ``parse_dispatched_spec``).
        project_id: Project the execution belongs to (injected by the API).
        flow_name: Display name of the run; defaults to the spec name. A run with
            neither names each step's execution after the step alone.
        tags: Extra tags; merged with the spec's tags.
        backend_name: Hardware backend; defaults to the configured backend.
        approved_plan: For a run started from a stored plan, the plan it was approved as
            (``ApprovedCalibrationPlan``). The run then uses only the plan's own run defaults,
            never a saved flow's, and is stopped before anything is reserved or measured
            when the spec, the resolved steps, or the targets' qubits differ from the plan
            (see ``qdash.workflow.service._internal.plan_approval``).

    ``QDASH_WORKFLOW_ENGINE=v2`` on the worker runs the spec on Workflow Core V2 with the
    same Executions, records and results; unset, or ``v1``, on the V1 step runtime.
    """
    logger = get_run_logger()
    # An unknown engine is refused before the spec is read or anything reserved.
    engine = workflow_engine()
    approval = _parse_approved_plan(approved_plan)
    run = _plan_dispatched_run(spec, flow_name=flow_name, tags=tags, logger=logger)
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    note = spec_note(run.spec, run.steps)
    check = (
        _approve_dispatched_plan(
            approval, run, note, chip_id=chip_id, backend_name=context.backend_name
        )
        if approval is not None
        else None
    )
    settings = workflow_settings(
        context,
        flow_name=run.flow_name,
        tags=run.tags,
        note=note,
        default_run_parameters=run.spec.default_run_parameters or None,
        task_defaults=run.spec.canonical_task_parameters(),
        # An approved plan runs with its own defaults only: a saved flow of the same name
        # must not add any the approval did not show.
        **({"saved_flow_name": None} if check is not None else {}),
    )
    if engine == "v2":
        results, _ = run_spec_calibration_with_runtime(
            settings, run.spec, run.targets, run.steps, approved_plan=check
        )
        return results
    if check is None:
        return run_calibration(settings, run.targets, run.steps)
    return run_calibration(settings, run.targets, run.steps, approved_plan=check)
