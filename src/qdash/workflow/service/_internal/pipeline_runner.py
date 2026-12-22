"""Run a calibration pipeline on an owner runtime: plan, reserve, then one Execution per step.

:func:`run_pipeline` validates and records the plan, reserves its hardware once, and
opens a fresh Execution for every step it reaches: calibration steps through
:meth:`ExecutionRuntime.owned_execution`, transform steps through
:meth:`ExecutionRuntime.transform_execution`. The runtime keeps the reservation and
run identity across steps and is restored to its own settings when the pipeline ends.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger

from qdash.datamodel.step_record import (
    NOTE_STEP_KEY,
    NOTE_STEP_KIND,
    NOTE_STEP_TYPE,
    NOTE_TRANSFORM_RESULT,
)
from qdash.plugin_sdk import WiringCapability
from qdash.workflow.backends.adapters import resolve_backend_class_capability
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine.task_parameters import RUN

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.workflow.service._internal.plan_approval import ApprovedPlanCheck
    from qdash.workflow.service._internal.runtime.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.types import CalibrationPlanDict, PipelineResultsDict
    from qdash.workflow.service.steps.base import Step, TransformStep
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import Target


def configured_layout(step: Any) -> str | None:
    """The configuration mode a ConfigureAll step selects, if any."""
    from qdash.workflow.service.steps.box_setup import ConfigureAll

    if not isinstance(step, ConfigureAll):
        return None
    run = step.calls()[0].settings().get(RUN, {})
    entry = run.get("configuration_mode")
    value = entry.get("value") if isinstance(entry, dict) else entry
    return value if isinstance(value, str) and value else None


def calibration_plan(runtime: ExecutionRuntime, steps: Sequence[Step]) -> CalibrationPlanDict:
    """The validated plan recorded in every step Execution's note.

    Lists each step's step_id and its resolved calls together with the
    workflow's per-task defaults and shared run defaults, and a digest of all
    of it that identifies this plan version on every task result
    (``invocation.plan_digest``). Each task result's own run and input
    parameter snapshots stay the record of what actually ran; the plan alone
    does not recreate hardware or calibration state.
    """
    from qdash.datamodel.task_call import calls_json, plan_digest
    from qdash.workflow.service._internal.types import PlanContentDict, PlannedStepDict
    from qdash.workflow.service.steps.base import CalibrationStep

    planned: list[PlannedStepDict] = []
    for index, step in enumerate(steps, start=1):
        entry: PlannedStepDict = {
            "index": index,
            "name": step.name,
            "type": type(step).__name__,
            "kind": "calibration" if isinstance(step, CalibrationStep) else "transform",
        }
        if isinstance(step, CalibrationStep):
            entry["step_id"] = step.resolved_step_id
            entry["continue_on_failure"] = step.continue_on_failure
            entry["calls"] = calls_json(step.calls())
        else:
            reference = {
                key: getattr(step, key)
                for key in ("step", "call_id", "metric", "threshold")
                if getattr(step, key, None) is not None
            }
            if reference:
                entry["reference"] = reference
        planned.append(entry)
    params, run = runtime.task_parameters, runtime.default_run_parameters
    plan = PlanContentDict(steps=planned, task_parameters=params, default_run_parameters=run)
    return {"digest": plan_digest(plan), **plan}


def run_transform_step(
    runtime: ExecutionRuntime, step: TransformStep, targets: Target, ctx: StepContext
) -> tuple[StepContext, dict[str, Any]]:
    """Run a transform step in its own Execution and record its outcome there.

    The outcome is built from copies of the candidates, so later steps
    cannot change what was recorded.
    """
    from qdash.workflow.service.steps.base import CandidateSnapshot

    before = CandidateSnapshot.of(ctx)
    with runtime.transform_execution() as execution:
        if runtime.execution_id is not None:
            runtime.run_execution_ids.append(runtime.execution_id)
        ctx = step.execute(runtime, targets, ctx)
        record = step.result_record(before, ctx).model_dump(mode="json")
        execution.note.extra[NOTE_TRANSFORM_RESULT] = record
        # Stored now: completion reloads the Execution from the store first.
        execution.save()
    return ctx, record


def _step_note(
    pipeline_note: dict[str, Any],
    step: Step,
    *,
    index: int,
    key: str,
    transform: bool,
    pipeline_name: str | None,
) -> dict[str, Any]:
    """The note of the Execution one pipeline step opens."""
    note: dict[str, Any] = {
        **pipeline_note,
        "step_name": step.name,
        "step_index": index,
        NOTE_STEP_KEY: key,
        NOTE_STEP_KIND: "transform" if transform else "calibration",
        NOTE_STEP_TYPE: type(step).__name__,
        "pipeline_name": pipeline_name,
    }
    if not transform:
        note["step_id"] = getattr(step, "resolved_step_id", step.name)
    return note


def _pipeline_results(
    ctx: StepContext, transform_results: dict[str, dict[str, Any]]
) -> PipelineResultsDict:
    """The typed results a finished pipeline returns, omitting empty sections."""
    results: PipelineResultsDict = {
        "candidate_qids": ctx.candidate_qids,
        "candidate_couplings": ctx.candidate_couplings,
    }
    if ctx.filters:
        results["filters"] = ctx.filters
    if ctx.metadata:
        results["metadata"] = ctx.metadata
    if ctx.step_results:
        results["steps"] = ctx.step_results
    if transform_results:
        # Each transform step's recorded outcome by its step key, in plan order.
        results["transforms"] = transform_results
    return results


def run_pipeline(
    runtime: ExecutionRuntime,
    targets: Target,
    steps: Sequence[Step],
    *,
    approved_plan: ApprovedPlanCheck | None = None,
) -> PipelineResultsDict:
    """Reserve the whole plan, then run every step it reaches in ``runtime``, each in its own Execution.

    ``approved_plan`` checks a run started from a stored plan against that plan once its
    targets and steps are resolved, before anything is reserved or measured.

    Calibration steps open their Execution with
    :meth:`ExecutionRuntime.owned_execution`; transform steps with
    :meth:`ExecutionRuntime.transform_execution`, which records the step's outcome
    without hardware. The first step, of either kind, keeps the execution ID adopted
    while reserving. A step the run never reaches gets no Execution.

    Returns:
        Dictionary with typed results from each step
    """
    from qdash.workflow.service._internal.pipeline_resources import plan_pipeline_resources
    from qdash.workflow.service.steps.base import TransformStep
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.steps.pipeline import StepSequence, plan_step_keys

    run_logger = get_run_logger()
    if runtime.is_worker:
        raise RuntimeError("A worker session cannot run a pipeline")

    runtime._reservation.pipeline_active = True
    original_settings = base_settings = runtime.settings
    pipeline_flow_name = base_settings.flow_name

    try:
        # An unusable configured topology stops here: no hardware from a guess.
        # A layout the backend cannot drive is rejected before reserving hardware.
        mux_mapping = runtime.mux_mapping
        wiring = resolve_backend_class_capability(
            backend_class(runtime.backend_name), WiringCapability
        )
        if wiring is not None:
            wiring.validate_mux_mapping(mux_mapping)
        qids = targets.to_qids(
            runtime.chip_id, mux_mapping=mux_mapping, backend_name=runtime.backend_name
        )
        # Validate pipeline dependencies, step ids and filter references
        pipeline = StepSequence(steps)
        # Manual rounds are checked against the chip before anything is
        # reserved or measured, so a bad round fails the run up front.
        for step in pipeline:
            step.preflight(runtime)
            step.preflight_targets(runtime, targets)
        if approved_plan is not None:
            approved_plan(
                targets=targets,
                qids=qids,
                steps=list(pipeline),
                default_run_parameters=runtime.default_run_parameters,
                task_parameters=runtime.task_parameters,
            )
        plan = calibration_plan(runtime, list(pipeline))
        runtime.plan_digest = plan["digest"]
        # Resolved before anything is reserved, named after the whole pipeline.
        identity = runtime._calibration_note(pipeline_flow_name)
        runtime.run_identity = dict(identity)
        runtime.run_execution_ids = []
        pipeline_note = {**(base_settings.note or {}), "calibration_plan": plan, **identity}
        runtime._acquire_resource_scope(
            plan_pipeline_resources(
                runtime.chip_id,
                targets,
                steps,
                mux_mapping=mux_mapping,
                backend_name=runtime.backend_name,
            )
        )
        run_logger.info("Starting calibration pipeline with %s steps", len(pipeline))

        ctx = StepContext()
        ctx.candidate_qids = qids
        keys = plan_step_keys(list(pipeline))
        transform_results: dict[str, dict[str, Any]] = {}
        has_flow_name = pipeline_flow_name is not None and pipeline_flow_name != ""

        for i, step in enumerate(pipeline):
            run_logger.info("Step %s/%s: %s", i + 1, len(pipeline), step.name)
            transform_step = step if isinstance(step, TransformStep) else None
            transform = transform_step is not None
            if not transform:
                runtime._validate_resource_scope({"qids": ctx.candidate_qids})
                layout = configured_layout(step)
                if layout is not None:
                    # The step, the steps after it and their workers share the layout.
                    base_settings = base_settings.with_configuration_mode(layout)
                    runtime._configuration_mode = layout
            step_settings = base_settings.with_metadata(
                flow_name=f"{pipeline_flow_name}_{step.name}" if has_flow_name else step.name,
                note=_step_note(
                    pipeline_note,
                    step,
                    index=i + 1,
                    key=keys[i],
                    transform=transform,
                    pipeline_name=pipeline_flow_name,
                ),
            )
            if i:
                runtime._start_next_step(step_settings)
            else:
                # The first step keeps an execution_id adopted while reserving.
                runtime.settings = step_settings
            try:
                if transform_step is not None:
                    ctx, transform_results[keys[i]] = run_transform_step(
                        runtime, transform_step, targets, ctx
                    )
                    continue
                with runtime.owned_execution(
                    ctx.candidate_qids, connect_backend=step.connect_parent_backend
                ):
                    if runtime.execution_id is not None:
                        runtime.run_execution_ids.append(runtime.execution_id)
                    ctx = step.execute(runtime, targets, ctx)
            except Exception:
                run_logger.exception("Step %s failed", step.name)
                raise

        run_logger.info("Pipeline completed successfully")

    except BaseException as exc:
        with contextlib.suppress(Exception):
            run_logger.exception(
                "Pipeline aborted by %s (cause=%s, context=%s, group=%s)",
                type(exc).__name__,
                type(exc.__cause__).__name__ if exc.__cause__ else None,
                type(exc.__context__).__name__ if exc.__context__ else None,
                [type(sub).__name__ for sub in getattr(exc, "exceptions", [])] or None,  # noqa: TRY401  # only sub-exception type names, not the message
            )
        raise
    finally:
        runtime.settings = original_settings
        runtime._configuration_mode = original_settings.configuration_mode
        runtime.plan_digest = None
        runtime._reservation.pipeline_active = False
        runtime._transform_record = None
        runtime._release_lock_if_acquired()

    return _pipeline_results(ctx, transform_results)
