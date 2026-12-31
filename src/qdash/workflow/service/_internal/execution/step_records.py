"""What a run records about its plan and its steps, and the steps the step runtime runs.

A run records one validated plan (:func:`calibration_plan`, its digest on every task
result) and, in the note of each Execution it opens, the step that Execution runs
(:func:`step_note`); a finished run returns its steps' typed results (:func:`step_results`).
:func:`run_transform_step` runs a transform step (a filter, a CR schedule) in an Execution
of its own, without hardware. The run itself is driven by
:mod:`~qdash.workflow.service._internal.execution.v2_service_runner`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.datamodel.step_record import (
    NOTE_STEP_KEY,
    NOTE_STEP_KIND,
    NOTE_STEP_TYPE,
    NOTE_TRANSFORM_RESULT,
)
from qdash.workflow.engine.task_parameters import RUN

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.workflow.service._internal.runtime.runtime import CalibrationRuntime
    from qdash.workflow.service._internal.types import CalibrationPlanDict, StepResultsDict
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


def calibration_plan(runtime: CalibrationRuntime, steps: Sequence[Step]) -> CalibrationPlanDict:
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
    runtime: CalibrationRuntime, step: TransformStep, targets: Target, ctx: StepContext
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


def step_note(
    run_note: dict[str, Any],
    step: Step,
    *,
    index: int,
    key: str,
    transform: bool,
    run_name: str | None,
) -> dict[str, Any]:
    """The note of the Execution one step opens."""
    note: dict[str, Any] = {
        **run_note,
        "step_name": step.name,
        "step_index": index,
        NOTE_STEP_KEY: key,
        NOTE_STEP_KIND: "transform" if transform else "calibration",
        NOTE_STEP_TYPE: type(step).__name__,
        "pipeline_name": run_name,
    }
    if not transform:
        note["step_id"] = getattr(step, "resolved_step_id", step.name)
    return note


def step_results(ctx: StepContext, transform_results: dict[str, dict[str, Any]]) -> StepResultsDict:
    """The typed results a finished run returns, omitting empty sections."""
    results: StepResultsDict = {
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
