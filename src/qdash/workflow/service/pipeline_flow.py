"""System flow that runs a declarative calibration pipeline spec.

``CalibrationPipelineSpec`` (``qdash.datamodel.calibration_pipeline``) is what
an agent or the UI submits through ``POST /calibration-pipelines/execute``. The
API validates it; this flow only maps it onto the same Step classes the
templates use and runs them like ``CalibrationSession.run``; a workflow's
``qdash.calibration`` definitions go through the same mapping. Nothing in the spec can
reach code outside that mapping.

Registered on worker startup as the ``system-calibration-pipeline`` deployment
(see ``register_system_flows.py``), so no FlowDocument is needed.
"""

from __future__ import annotations

from typing import Annotated, Any, NamedTuple, Protocol

from prefect import flow, get_run_logger
from pydantic import Field

from qdash.datamodel.calibration_pipeline import (
    SPEC_VERSION,
    STEP_CATALOG,
    BringUpStep,
    CalibrationPipelineSpec,
    ConfigureAllStep,
    CustomOneQubitStep,
    CustomTwoQubitStep,
    FilterByMetricStep,
    FilterByStatusStep,
    GenerateCRScheduleStep,
    OneQubitCheckStep,
    OneQubitFineTuneStep,
    PipelineStep,
    PipelineTargets,
    TwoQubitCalibrationStep,
    migrate_pipeline_spec,
    step_id,
)
from qdash.datamodel.calibration_plan import (
    APPROVED_PLAN_CONTRACT,
    APPROVED_PLAN_CONTRACT_KEY,
    ApprovedPipelinePlan,
)
from qdash.datamodel.step_record import PLAN_RECORDS_TRANSFORMS
from qdash.workflow.service._internal.lifecycle import (
    on_flow_cancellation,
    on_flow_crashed,
    on_flow_failure,
)
from qdash.workflow.service._internal.runs import run_calibration, workflow_settings

# Imported at runtime: Prefect and tests resolve the flow's type hints.
from qdash.workflow.service._internal.types import PipelineResultsDict  # noqa: TC001
from qdash.workflow.service.context import resolve_calib_context
from qdash.workflow.service.plan_approval import ApprovedPlanCheck, check_dispatched_plan
from qdash.workflow.service.steps import (
    BringUp,
    ConfigureAll,
    CustomOneQubit,
    CustomTwoQubit,
    FilterByMetric,
    FilterByStatus,
    GenerateCRSchedule,
    OneQubitCheck,
    OneQubitFineTune,
    Step,
    TwoQubitCalibration,
)
from qdash.workflow.service.targets import CouplingTargets, MuxTargets, QubitTargets, Target


class _FlowLogger(Protocol):
    """The logging calls the pipeline flow makes; a Prefect run logger satisfies it."""

    def info(self, msg: str, /, *args: object) -> object: ...

    def warning(self, msg: str, /, *args: object) -> object: ...


class _PipelineRun(NamedTuple):
    """A dispatched spec resolved into what the run executes and how it is named."""

    spec: CalibrationPipelineSpec
    targets: Target
    steps: list[Step]
    # None leaves the run unnamed: each step's execution is then named after the step.
    flow_name: str | None
    tags: list[str]


def build_targets(spec: CalibrationPipelineSpec) -> Target:
    """The Target the spec starts from."""
    return build_target(spec.targets)


def build_target(targets: PipelineTargets) -> Target:
    """The runtime Target of a spec's ``targets``; pairs keep their direction."""
    if targets.mux_ids is not None and len(targets.mux_ids) > 0:
        return MuxTargets(mux_ids=list(targets.mux_ids), exclude_qids=list(targets.exclude_qids))
    if targets.pairs is not None and len(targets.pairs) > 0:
        return CouplingTargets(pairs=[(control, target) for control, target in targets.pairs])
    # the spec validator guarantees exactly one kind
    if targets.qids is None:
        raise RuntimeError("targets.qids is not set")
    return QubitTargets(qids=list(targets.qids))


def _qubit_rounds(rounds: list[list[str]] | None) -> list[list[str]] | None:
    return [list(round_) for round_ in rounds] if rounds is not None else None


def _two_qubit_mode(step: TwoQubitCalibrationStep | CustomTwoQubitStep) -> dict[str, Any]:
    """Mode arguments: manual rounds as tuples, or the automatic group cap."""
    if step.execution_mode == "manual":
        rounds = [[(pair[0], pair[1]) for pair in round_] for round_ in step.rounds or []]
        return {"execution_mode": "manual", "rounds": rounds}
    return {"execution_mode": "automatic", "max_parallel_ops": step.max_parallel_ops}


def build_step(step: PipelineStep) -> Step:
    """The Step object for one spec entry.

    Task calls are passed through unchanged; the Step classes apply the same
    defaults and call id rules as the spec.
    """
    if isinstance(step, ConfigureAllStep):
        return ConfigureAll(
            mux_ids=list(step.mux_ids) if step.mux_ids is not None else None,
            call=step.call,
            step_id=step.step_id,
        )
    if isinstance(step, BringUpStep):
        if step.tasks is not None:
            return BringUp(
                tasks=list(step.tasks), execution_mode=step.execution_mode, step_id=step.step_id
            )
        return BringUp(execution_mode=step.execution_mode, step_id=step.step_id)
    if isinstance(step, OneQubitCheckStep):
        return OneQubitCheck(
            execution_mode=step.execution_mode,
            tasks=list(step.tasks) if step.tasks is not None else None,
            configure=step.configure,
            rounds=_qubit_rounds(step.rounds),
            step_id=step.step_id,
        )
    if isinstance(step, OneQubitFineTuneStep):
        return OneQubitFineTune(
            execution_mode=step.execution_mode,
            tasks=list(step.tasks) if step.tasks is not None else None,
            configure=step.configure,
            rounds=_qubit_rounds(step.rounds),
            step_id=step.step_id,
        )
    if isinstance(step, CustomOneQubitStep):
        return CustomOneQubit(
            step_name=step.step_name,
            tasks=list(step.tasks),
            execution_mode=step.execution_mode,
            continue_on_failure=step.continue_on_failure,
            rounds=_qubit_rounds(step.rounds),
        )
    if isinstance(step, FilterByStatusStep):
        return FilterByStatus(step=step.step, call_id=step.call_id)
    if isinstance(step, FilterByMetricStep):
        return FilterByMetric(
            metric=step.metric,
            threshold=step.threshold,
            step=step.step,
            call_id=step.call_id,
        )
    if isinstance(step, GenerateCRScheduleStep):
        return GenerateCRSchedule(max_parallel_ops=step.max_parallel_ops, inverse=step.inverse)
    if isinstance(step, TwoQubitCalibrationStep):
        return TwoQubitCalibration(
            tasks=list(step.tasks) if step.tasks is not None else None,
            **_two_qubit_mode(step),
            step_id=step.step_id,
        )
    if isinstance(step, CustomTwoQubitStep):
        return CustomTwoQubit(
            step_name=step.step_name,
            tasks=list(step.tasks),
            **_two_qubit_mode(step),
            continue_on_failure=step.continue_on_failure,
        )
    raise ValueError(f"unsupported pipeline step: {step!r}")


def build_steps(spec: CalibrationPipelineSpec) -> list[Step]:
    """Step objects for the whole spec, in order."""
    return [build_step(step) for step in spec.steps]


def pipeline_note(spec: CalibrationPipelineSpec, steps: list[Step]) -> dict[str, Any]:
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


def parse_dispatched_spec(spec: dict[str, Any], logger: _FlowLogger) -> CalibrationPipelineSpec:
    """Parse a spec handed to the worker, converting a queued version 1 request.

    The API only dispatches version 2 specs. A run queued before the upgrade can
    still carry a version 1 spec; it is converted here, at the flow boundary,
    with :func:`migrate_pipeline_spec` (the same conversion the API offers), and
    the conversion is logged. Nothing else accepts version 1. A queued spec that
    still uses the removed one-qubit ``mode`` raises
    :class:`~qdash.datamodel.calibration_pipeline.LegacyExecutionModeError`.
    """
    migration = migrate_pipeline_spec(spec)
    if migration.changed:
        logger.warning(
            "Converted a queued version 1 calibration pipeline spec to version 2: %s",
            "; ".join(migration.notes or ["task names became TaskCall entries"]),
        )
    return CalibrationPipelineSpec.model_validate(migration.spec)


def _parse_approved_plan(approved_plan: dict[str, Any] | None) -> ApprovedPipelinePlan | None:
    if approved_plan is None or len(approved_plan) == 0:
        return None
    return ApprovedPipelinePlan.model_validate(approved_plan)


def _plan_pipeline_run(
    spec: dict[str, Any],
    *,
    flow_name: str | None,
    tags: list[str] | None,
    logger: _FlowLogger,
) -> _PipelineRun:
    """Parse the dispatched spec and build the targets and steps it runs."""
    parsed = parse_dispatched_spec(spec, logger)
    run = _PipelineRun(
        spec=parsed,
        targets=build_targets(parsed),
        steps=build_steps(parsed),
        flow_name=flow_name or parsed.name,
        tags=sorted({*(tags or []), *parsed.tags}),
    )
    logger.info(
        "Pipeline '%s': %s steps, %s task calls per target, targets=%s",
        run.flow_name or "unnamed",
        len(run.steps),
        len(parsed.all_tasks()),
        parsed.targets.model_dump(exclude_none=True),
    )
    return run


def _approve_dispatched_plan(
    approval: ApprovedPipelinePlan,
    run: _PipelineRun,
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
    name="calibration-pipeline",
    on_cancellation=[on_flow_cancellation],
    on_failure=[on_flow_failure],
    on_crashed=[on_flow_crashed],
)
def calibration_pipeline(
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
) -> PipelineResultsDict:
    """Run one validated pipeline spec as a calibration.

    Args:
        username: User the execution is attributed to.
        chip_id: Chip to calibrate.
        spec: ``CalibrationPipelineSpec`` as JSON. Re-validated here so a spec
            that bypassed the API is still held to the same shape; a queued
            version 1 spec is converted first (see ``parse_dispatched_spec``).
        project_id: Project the execution belongs to (injected by the API).
        flow_name: Display name of the run; defaults to the spec name. A run with
            neither names each step's execution after the step alone.
        tags: Extra tags; merged with the spec's tags.
        backend_name: Hardware backend; defaults to the configured backend.
        approved_plan: For a run started from a stored plan, the plan it was approved as
            (``ApprovedPipelinePlan``). The run then uses only the plan's own run defaults,
            never a saved flow's, and is stopped before anything is reserved or measured
            when the spec, the resolved steps, or the targets' qubits differ from the plan
            (see ``qdash.workflow.service.plan_approval``).
    """
    logger = get_run_logger()
    approval = _parse_approved_plan(approved_plan)
    run = _plan_pipeline_run(spec, flow_name=flow_name, tags=tags, logger=logger)
    context = resolve_calib_context(username, chip_id, project_id=project_id, backend=backend_name)
    note = pipeline_note(run.spec, run.steps)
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
    if check is None:
        return run_calibration(settings, run.targets, run.steps)
    return run_calibration(settings, run.targets, run.steps, approved_plan=check)
