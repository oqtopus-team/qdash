"""The planned workflow of one calibration run, with the execution behind each segment.

The plan comes only from the spec the run ran and the logical graph built from it, never from
a flow template, which may have changed since. A run launched through the API stores its spec;
one a Python flow started records the spec of each of its ``session.run()`` calls on that
call's first Execution. What happened comes from the run's own executions and their tasks. The segments follow the workflow engine's lowering: consecutive calibration
steps form one segment, and a transform or hardware-mode step is a barrier of its own.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.workflow_overview import (
    MAX_OVERVIEW_SAMPLES,
    BackendChangeSummary,
    FilterDeltaSummary,
    TargetPlanSummaryView,
    WorkflowOverviewEdge,
    WorkflowOverviewSegment,
    WorkflowOverviewStep,
    WorkflowRunOverview,
)
from qdash.api.services.execution.step_status import (
    OPEN_STEP_STATUSES,
    latest_attempts,
    lone_step_status,
    segment_step_keys,
    segment_step_status,
    task_counts,
)
from qdash.datamodel.calibration_spec import (
    HARDWARE_BATCH_MODES,
    BringUpStep,
    CalibrationSpec,
    ConfigureAllStep,
    OneQubitStep,
    step_calls,
)
from qdash.datamodel.calibration_spec.graph import build_logical_workflow_graph
from qdash.datamodel.step_record import (
    NOTE_STEP_KEY,
    NOTE_WORKFLOW_CALL_ID,
    NOTE_WORKFLOW_SPEC,
    read_transform_record,
)

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec import CalibrationSpecStep
    from qdash.datamodel.calibration_spec.graph import BarrierMode, LogicalStepNode
    from qdash.repository.execution_history import ExecutionHistoryRecord
    from qdash.repository.task_result_history import TaskProgressRow

# Execution note key of each step's target plan, by step key.
_TARGET_PLAN_NOTE_KEY = "target_plan"


@dataclass(frozen=True)
class _PlannedStep:
    node: LogicalStepNode
    step: CalibrationSpecStep
    barrier: BarrierMode
    execution: ExecutionHistoryRecord | None


def build_workflow_overview(
    spec: Mapping[str, Any] | None,
    executions: Sequence[ExecutionHistoryRecord],
    task_rows: Mapping[str, Sequence[TaskProgressRow]],
    *,
    first_execution_id: str | None = None,
    backend_name: str = "",
    ended: bool = False,
) -> WorkflowRunOverview | None:
    """The workflow of the run launched with ``spec``, or None when it cannot be told.

    Without ``spec`` the ones its executions recorded are read. None is for a run with
    neither, one whose spec this release no longer reads, and one that ran each calibration
    step in an Execution of its own, before segments existed. ``executions`` are the run's,
    oldest first, and ``task_rows`` their task results by execution ID.
    ``first_execution_id`` is the row created at dispatch, which names no step until the flow
    adopts it. ``ended`` says that a step without an Execution will never run.
    """
    if spec is not None:
        return _call_overview(
            spec,
            executions,
            task_rows,
            first_execution_id=first_execution_id,
            backend_name=backend_name,
            ended=ended,
        )
    calls = _recorded_calls(executions)
    if not calls:
        return None
    overviews: list[WorkflowRunOverview] = []
    for position, (call_spec, call_executions) in enumerate(calls, start=1):
        # A flow makes one call after another, so a call before the last has returned.
        returned = position < len(calls) and not any(
            execution.status in OPEN_STEP_STATUSES for execution in call_executions
        )
        overview = _call_overview(
            call_spec,
            call_executions,
            task_rows,
            first_execution_id=first_execution_id,
            backend_name=backend_name,
            ended=ended or returned,
        )
        if overview is None:
            return None
        overviews.append(overview)
    return overviews[0] if len(overviews) == 1 else _combined(overviews)


def _recorded_calls(
    executions: Sequence[ExecutionHistoryRecord],
) -> list[tuple[Mapping[str, Any], list[ExecutionHistoryRecord]]]:
    """Each call's recorded spec with its executions, in the order the calls started.

    Empty when any step cannot be placed in a call with a spec: part of a run is never shown
    as all of it.
    """
    grouped: dict[str, list[ExecutionHistoryRecord]] = {}
    for execution in executions:
        call_id = (execution.note or {}).get(NOTE_WORKFLOW_CALL_ID)
        if isinstance(call_id, str):
            grouped.setdefault(call_id, []).append(execution)
        elif _step_keys_of(execution):
            return []
    calls: list[tuple[Mapping[str, Any], list[ExecutionHistoryRecord]]] = []
    for own in grouped.values():
        spec = next(
            (
                recorded
                for execution in own
                if isinstance(recorded := (execution.note or {}).get(NOTE_WORKFLOW_SPEC), Mapping)
            ),
            None,
        )
        if spec is None:
            return []
        calls.append((spec, own))
    return calls


def _combined(overviews: Sequence[WorkflowRunOverview]) -> WorkflowRunOverview:
    """Several calls of one run as one overview, each call's IDs prefixed with its number.

    Calls may repeat step keys and always repeat segment IDs. No edge joins two calls: only
    the flow's own code knows how one leads to the next.
    """
    segments: list[WorkflowOverviewSegment] = []
    edges: list[WorkflowOverviewEdge] = []
    for call, overview in enumerate(overviews, start=1):
        prefix = f"call-{call}:"
        segments += [
            segment.model_copy(
                update={
                    "segment_id": prefix + segment.segment_id,
                    "call_index": call,
                    "steps": [
                        step.model_copy(update={"key": prefix + step.key}) for step in segment.steps
                    ],
                }
            )
            for segment in overview.segments
        ]
        edges += [
            edge.model_copy(
                update={"from_key": prefix + edge.from_key, "to_key": prefix + edge.to_key}
            )
            for edge in overview.edges
        ]
    return WorkflowRunOverview(segments=segments, edges=edges)


def _call_overview(
    spec: Mapping[str, Any],
    executions: Sequence[ExecutionHistoryRecord],
    task_rows: Mapping[str, Sequence[TaskProgressRow]],
    *,
    first_execution_id: str | None,
    backend_name: str,
    ended: bool,
) -> WorkflowRunOverview | None:
    """The workflow of one ``spec`` and the executions that ran it, or None if unreadable."""
    try:
        parsed = CalibrationSpec.model_validate(spec)
        graph = build_logical_workflow_graph(parsed)
    except ValueError:
        return None

    by_key: dict[str, ExecutionHistoryRecord] = {}
    for execution in executions:
        keys = _step_keys_of(execution)
        if not keys and "step_index" in (execution.note or {}):
            # A step recorded before executions named theirs: it cannot be placed.
            return None
        for key in keys:
            by_key.setdefault(key, execution)
    dispatched = next((e for e in executions if e.execution_id == first_execution_id), None)
    if dispatched is not None and not _step_keys_of(dispatched):
        by_key.setdefault(graph.nodes[0].key, dispatched)

    planned: list[_PlannedStep] = []
    for node, step in zip(graph.nodes, parsed.steps, strict=True):
        execution = by_key.get(node.key)
        barrier = _barrier_mode(node, step, execution)
        if barrier == "none" and _ran_alone(execution):
            return None
        planned.append(_PlannedStep(node, step, barrier, execution))

    unreached = "skipped" if ended else "pending"
    segments = [
        _segment(steps, segment_id, backend_name, task_rows, unreached)
        for segment_id, steps in _grouped(planned)
    ]
    segment_of = {step.key: segment.segment_id for segment in segments for step in segment.steps}
    barrier_of = {entry.node.key: entry.barrier for entry in planned}
    return WorkflowRunOverview(
        spec_digest=graph.digest,
        segments=segments,
        edges=[
            WorkflowOverviewEdge(
                from_key=edge.from_key,
                to_key=edge.to_key,
                reason=(
                    "hardware_mode"
                    if edge.reason == "order" and barrier_of[edge.from_key] == "hardware_mode"
                    else edge.reason
                ),
                is_global_barrier=segment_of[edge.from_key] != segment_of[edge.to_key],
            )
            for edge in graph.edges
        ],
    )


def _step_keys_of(execution: ExecutionHistoryRecord) -> list[str]:
    """The keys of the steps ``execution`` ran; none for one that names no step."""
    keys = segment_step_keys(execution)
    if keys is not None:
        return keys
    key = (execution.note or {}).get(NOTE_STEP_KEY)
    return [key] if isinstance(key, str) else []


def _ran_alone(execution: ExecutionHistoryRecord | None) -> bool:
    """Whether ``execution`` ran one step outside any segment."""
    return (
        execution is not None
        and segment_step_keys(execution) is None
        and bool(_step_keys_of(execution))
    )


def _barrier_mode(
    node: LogicalStepNode, step: CalibrationSpecStep, execution: ExecutionHistoryRecord | None
) -> BarrierMode:
    """How the engine separates ``node`` from the steps around it.

    A step that batches the hardware itself is a hardware-mode barrier too. So is a bring-up
    with a MUX-level task, which only the worker's task registry knows: it shows once the
    step's Execution exists, outside any segment.
    """
    if node.barrier_mode != "none":
        return node.barrier_mode
    if isinstance(step, BringUpStep | OneQubitStep) and step.execution_mode in HARDWARE_BATCH_MODES:
        return "hardware_mode"
    if isinstance(step, BringUpStep) and _ran_alone(execution):
        return "hardware_mode"
    return "none"


def _grouped(planned: Sequence[_PlannedStep]) -> list[tuple[str, list[_PlannedStep]]]:
    """The steps of each segment with its ID, as the engine names it."""
    groups: list[tuple[str, list[_PlannedStep]]] = []
    calibrations = 0
    previous: BarrierMode | None = None
    for entry in planned:
        if entry.barrier != "none":
            groups.append((entry.node.key, [entry]))
        elif previous == "none":
            groups[-1][1].append(entry)
        else:
            calibrations += 1
            groups.append((f"segment-{calibrations}", [entry]))
        previous = entry.barrier
    return groups


def _segment(
    entries: Sequence[_PlannedStep],
    segment_id: str,
    backend_name: str,
    task_rows: Mapping[str, Sequence[TaskProgressRow]],
    unreached: str,
) -> WorkflowOverviewSegment:
    first = entries[0]
    execution = next((e.execution for e in entries if e.execution is not None), None)
    status = execution.status if execution is not None else unreached
    note = (execution.note if execution is not None else None) or {}
    plans = note.get(_TARGET_PLAN_NOTE_KEY)
    plans = plans if isinstance(plans, Mapping) else {}
    step_status = segment_step_status if first.barrier == "none" else lone_step_status
    rows = task_rows.get(execution.execution_id, ()) if execution is not None else ()
    steps: list[WorkflowOverviewStep] = []
    for entry in entries:
        # A segment runs several steps, so a step reads only the tasks that name it.
        tasks = latest_attempts(
            row for row in rows if first.barrier != "none" or row.step_id == entry.node.key
        )
        steps.append(
            WorkflowOverviewStep(
                index=entry.node.index,
                key=entry.node.key,
                step_id=entry.node.step_id,
                name=entry.node.name,
                step_type=entry.node.type,
                kind=entry.node.kind,
                barrier_mode=entry.barrier,
                status=step_status(status, tasks) if execution is not None else unreached,
                call_ids=list(entry.node.call_ids),
                task_names=list(entry.node.task_names),
                continue_on_failure=entry.node.continue_on_failure,
                target_plan=_target_plan(plans.get(entry.node.key)),
                **task_counts(tasks).model_dump(),
            )
        )
    return WorkflowOverviewSegment(
        segment_id=segment_id,
        kind="calibration" if first.barrier == "none" else "barrier",
        barrier_reason=first.barrier,
        execution_id=execution.execution_id if execution is not None else None,
        status=status,
        steps=steps,
        filter_delta=_filter_delta(note) if first.barrier == "transform" else None,
        backend_change=(
            _backend_change(first.step, backend_name) if first.barrier == "hardware_mode" else None
        ),
    )


def _target_plan(raw: object) -> TargetPlanSummaryView | None:
    """A recorded target plan without its target lists, or None when absent or unreadable."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("selected_targets"), list):
        return None
    selected = _texts(raw["selected_targets"])
    excluded = raw.get("excluded")
    excluded = excluded if isinstance(excluded, list) else []
    reasons = Counter(
        reason
        for entry in excluded
        if isinstance(entry, Mapping) and isinstance(reason := entry.get("reason"), str)
    )
    groups = raw.get("ordering_groups")
    metadata = raw.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    recorded_hints = raw.get("batch_hints")
    hints = (
        list(dict.fromkeys(_texts(list(recorded_hints.values()))))
        if isinstance(recorded_hints, Mapping)
        else None
    )
    return TargetPlanSummaryView(
        planner=_first_text(metadata, "planner_name", "planner"),
        selected_count=len(selected),
        sample_selected=selected[:MAX_OVERVIEW_SAMPLES],
        excluded_count=len(excluded),
        excluded_reasons=dict(reasons.most_common(MAX_OVERVIEW_SAMPLES)),
        ordering_group_count=len(groups) if isinstance(groups, list) else 0,
        directionality=_first_text(metadata, "directionality", "direction"),
        batch_hint_count=len(hints) if hints is not None else None,
        sample_batch_hints=(hints or [])[:MAX_OVERVIEW_SAMPLES],
    )


def _filter_delta(note: dict[str, Any]) -> FilterDeltaSummary | None:
    """What a filter kept; None before it ended and for a transform that filters nothing."""
    record = read_transform_record(note)
    if record is None or record.kind != "filter":
        return None
    before, after = len(record.input_qids), len(record.output_qids)
    summary = record.criteria or record.message or ""
    if record.source_found is False:
        summary = record.message or "No result to filter by; every candidate kept"
    return FilterDeltaSummary(
        before_count=before, after_count=after, removed_count=before - after, summary=summary
    )


def _backend_change(step: CalibrationSpecStep, backend_name: str) -> BackendChangeSummary:
    layout = None
    if isinstance(step, ConfigureAllStep):
        entry = step_calls(step)[0].settings().get("run", {}).get("configuration_mode")
        layout = entry.get("value") if isinstance(entry, Mapping) else entry
    return BackendChangeSummary(
        backend=backend_name or None,
        configuration_mode=layout if isinstance(layout, str) and layout else None,
        execution_mode=(
            step.execution_mode if isinstance(step, BringUpStep | OneQubitStep) else None
        ),
    )


def _texts(values: Sequence[object]) -> list[str]:
    return [value for value in values if isinstance(value, str)]


def _first_text(values: Mapping[str, Any], *names: str) -> str | None:
    return next((v for name in names if isinstance(v := values.get(name), str) and v), None)
