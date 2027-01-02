"""The planned workflow of one calibration run, with the execution behind each segment.

The plan comes only from the spec the run ran and the logical graph built from it, never from
a flow template, which may have changed since. A run launched through the API stores its spec;
one a Python flow started records the spec of each of its ``session.run()`` calls on that
call's first Execution. What happened comes from the run's own executions and their tasks.

The segments follow the workflow engine's lowering. Consecutive calibration, filter and
``Barrier`` steps form one segment, split before a two-qubit step that picks its couplings from
every earlier result and before a step with another scheduling policy; a transform or
hardware-mode step is a barrier of its own.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.schemas.workflow_overview import (
    MAX_OVERVIEW_SAMPLES,
    BackendChangeSummary,
    SkippedRunsSummary,
    TargetPlanSummaryView,
    WorkflowOverviewEdge,
    WorkflowOverviewSegment,
    WorkflowOverviewStep,
    WorkflowRunOverview,
)
from qdash.api.services.execution.step_status import (
    OPEN_STEP_STATUSES,
    filter_result,
    latest_attempts,
    lone_step_status,
    ran_after,
    segment_boundary,
    segment_step_keys,
    segment_step_status,
    task_counts,
    taskless_step_status,
)
from qdash.common.scheduling_policies import scheduling_policy_name
from qdash.datamodel.calibration_spec import (
    HARDWARE_BATCH_MODES,
    BringUpStep,
    CalibrationSpec,
    ConfigureAllStep,
    OneQubitStep,
    TwoQubitStep,
    step_calls,
)
from qdash.datamodel.calibration_spec.graph import build_logical_workflow_graph
from qdash.datamodel.step_record import (
    NOTE_SCHEDULING_POLICY,
    NOTE_STEP_KEY,
    NOTE_WORKFLOW_CALL_ID,
    NOTE_WORKFLOW_SPEC,
    read_filter_records,
)

if TYPE_CHECKING:
    from qdash.datamodel.calibration_spec import CalibrationSpecStep
    from qdash.datamodel.calibration_spec.graph import (
        BarrierMode,
        ControlEdge,
        ControlEdgeReason,
        LogicalStepNode,
    )
    from qdash.repository.execution_history import ExecutionHistoryRecord
    from qdash.repository.task_result_history import TaskProgressRow

# Execution note keys of each step's target plan, by step key, and of the engine's own account.
_TARGET_PLAN_NOTE_KEY = "target_plan"
_RUNTIME_NOTE_KEY = "runtime"
# The planner that runs the couplings it is given, whatever earlier steps measured.
_IDENTITY_PLANNER = "identity"


@dataclass(frozen=True)
class _PlannedStep:
    node: LogicalStepNode
    step: CalibrationSpecStep
    barrier: BarrierMode
    execution: ExecutionHistoryRecord | None
    planned_late: bool
    scheduling_policy: str | None


@dataclass
class _Group:
    segment_id: str
    entries: list[_PlannedStep]
    boundary: Literal["planning", "policy"] | None = None

    @property
    def barrier(self) -> BarrierMode:
        """Why the group is a barrier; ``explicit`` when only ``Barrier`` steps are in it."""
        modes = {entry.barrier for entry in self.entries}
        return self.entries[0].barrier if len(modes) == 1 else "none"

    @property
    def execution(self) -> ExecutionHistoryRecord | None:
        return next((e.execution for e in self.entries if e.execution is not None), None)

    @property
    def scheduling_policy(self) -> str | None:
        """The policy its steps run on by the spec; None while it has no scheduled step."""
        policies = (entry.scheduling_policy for entry in self.entries)
        return next((policy for policy in policies if policy is not None), None)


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
                    "steps": [_prefixed(step, prefix) for step in segment.steps],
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


def _prefixed(step: WorkflowOverviewStep, prefix: str) -> WorkflowOverviewStep:
    update: dict[str, Any] = {"key": prefix + step.key}
    if step.condition is not None:
        source_key = prefix + step.condition.source_key
        update["condition"] = step.condition.model_copy(update={"source_key": source_key})
    return step.model_copy(update=update)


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

    # A record without its backend's name says nothing about the planner.
    default_planner = (
        get_backend_manifest(backend_name).default_target_planners.get(
            "two_qubit", _IDENTITY_PLANNER
        )
        if backend_name
        else None
    )
    cr_scheduled = False
    planned: list[_PlannedStep] = []
    for node, step in zip(graph.nodes, parsed.steps, strict=True):
        execution = by_key.get(node.key)
        barrier = _barrier_mode(node, step, execution)
        if barrier == "none" and _ran_alone(execution):
            return None
        policy = _scheduling_policy(step) if barrier == "none" else None
        cr_scheduled = cr_scheduled or node.kind == "transform"
        late = _planned_late(step, default_planner, cr_scheduled=cr_scheduled)
        planned.append(_PlannedStep(node, step, barrier, execution, late, policy))

    groups = _grouped(planned)
    unreached = "skipped" if ended else "pending"
    segments: list[WorkflowOverviewSegment] = []
    for position, group in enumerate(groups):
        # No Execution names a barrier between two steps that separate the run anyway.
        passed = group.barrier == "explicit" and (
            any(later.execution is not None for later in groups[position + 1 :])
            or (position > 0 and segments[-1].status == "completed")
        )
        segments.append(
            _segment(group, backend_name, task_rows, "completed" if passed else unreached)
        )
    segment_of = {step.key: segment for segment in segments for step in segment.steps}
    barrier_of = {entry.node.key: entry.barrier for entry in planned}
    return WorkflowRunOverview(
        spec_digest=graph.digest,
        segments=segments,
        edges=[
            WorkflowOverviewEdge(
                from_key=edge.from_key,
                to_key=edge.to_key,
                reason=_edge_reason(edge, barrier_of, segment_of),
                is_global_barrier=(
                    edge.reason == "explicit_barrier"
                    or segment_of[edge.from_key] is not segment_of[edge.to_key]
                ),
            )
            for edge in graph.edges
        ],
    )


def _edge_reason(
    edge: ControlEdge,
    barrier_of: Mapping[str, BarrierMode],
    segment_of: Mapping[str, WorkflowOverviewSegment],
) -> ControlEdgeReason:
    """Why ``edge`` orders its steps, with what only the run's engine and backend add."""
    if edge.reason != "order":
        return edge.reason
    if barrier_of[edge.from_key] == "hardware_mode":
        return "hardware_mode"
    later = segment_of[edge.to_key]
    if later is not segment_of[edge.from_key] and later.boundary is not None:
        return later.boundary
    return "order"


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

    A step that batches the hardware itself is a hardware-mode barrier too. So was a bring-up
    with a MUX-level task in runs recorded before the scheduler ran those steps: it shows by
    the step's own Execution, outside any segment.
    """
    if node.barrier_mode != "none":
        return node.barrier_mode
    if isinstance(step, BringUpStep | OneQubitStep) and step.execution_mode in HARDWARE_BATCH_MODES:
        return "hardware_mode"
    if isinstance(step, BringUpStep) and _ran_alone(execution):
        return "hardware_mode"
    return "none"


def _planned_late(
    step: CalibrationSpecStep, default_planner: str | None, *, cr_scheduled: bool
) -> bool:
    """Whether ``step`` picks its couplings from every earlier result, as the engine decides it.

    Manual rounds, another step's couplings and, for a step that names no target planner, the groups
    of a CR schedule before it (``cr_scheduled``) are known beforehand. ``default_planner`` is
    the backend's, ``None`` when the record names no backend: only the step's Execution shows the
    split then.
    """
    if not isinstance(step, TwoQubitStep):
        return False
    if step.execution_mode == "manual" or step.targets_from is not None:
        return False
    if step.target_planner is None and cr_scheduled:
        return False
    return (step.target_planner or default_planner) not in (None, _IDENTITY_PLANNER)


def _scheduling_policy(step: CalibrationSpecStep) -> str | None:
    """The policy that orders ``step`` on the scheduler; None when the scheduler does not run it."""
    if isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep):
        return scheduling_policy_name(step.execution_mode, step.scheduling_policy)
    return None


def _boundary(group: _Group, entry: _PlannedStep) -> Literal["planning", "policy"] | None:
    """Why ``entry`` starts a segment of its own after the steps of ``group``; None if it does
    not. An Execution names every step planned with it, and why it was split from the last one.
    """
    by_spec: Literal["planning", "policy"] | None = None
    if entry.planned_late and any(e.node.kind != "barrier" for e in group.entries):
        by_spec = "planning"
    elif None not in (group.scheduling_policy, entry.scheduling_policy) and (
        group.scheduling_policy != entry.scheduling_policy
    ):
        by_spec = "policy"
    if group.execution is None or segment_step_keys(group.execution) is None:
        return by_spec
    if entry.execution is group.execution:
        return None
    recorded = segment_boundary(entry.execution) if entry.execution is not None else None
    # Without a record only the worker knew of the split: the backend's own planner made it.
    return recorded or by_spec or "planning"


def _grouped(planned: Sequence[_PlannedStep]) -> list[_Group]:
    """The steps of each segment, as the engine groups and names them."""
    groups: list[_Group] = []
    for entry in planned:
        previous = groups[-1] if groups else None
        if entry.barrier not in ("none", "explicit"):
            groups.append(_Group(entry.node.key, [entry]))
        elif previous is None or previous.barrier not in ("none", "explicit"):
            groups.append(_Group("", [entry]))
        elif (boundary := _boundary(previous, entry)) is not None:
            groups.append(_Group("", [entry], boundary=boundary))
        else:
            previous.entries.append(entry)
    calibrations = 0
    for group in groups:
        if group.barrier == "none":
            calibrations += 1
            group.segment_id = f"segment-{calibrations}"
        elif group.barrier == "explicit":
            group.segment_id = group.entries[0].node.key
    return groups


def _segment(
    group: _Group,
    backend_name: str,
    task_rows: Mapping[str, Sequence[TaskProgressRow]],
    unreached: str,
) -> WorkflowOverviewSegment:
    first, barrier, execution = group.entries[0], group.barrier, group.execution
    status = execution.status if execution is not None else unreached
    note = (execution.note if execution is not None else None) or {}
    plans = note.get(_TARGET_PLAN_NOTE_KEY)
    plans = plans if isinstance(plans, Mapping) else {}
    decisions = read_filter_records(note)
    rows = task_rows.get(execution.execution_id, ()) if execution is not None else ()
    steps: list[WorkflowOverviewStep] = []
    for entry in group.entries:
        # A segment runs several steps, so a step reads only the tasks that name it.
        tasks = latest_attempts(
            row for row in rows if barrier != "none" or row.step_id == entry.node.key
        )
        decided = decisions.get(entry.node.key)
        if execution is None:
            step_status = unreached
        elif entry.node.kind in ("filter", "barrier"):
            step_status = taskless_step_status(
                status,
                steps[-1].status if steps else None,
                kind=entry.node.kind,
                recorded=decided is not None,
                passed=ran_after(execution, entry.node.key, rows),
            )
        elif barrier == "none":
            step_status = segment_step_status(status, tasks)
        else:
            step_status = lone_step_status(status, tasks)
        steps.append(
            WorkflowOverviewStep(
                index=entry.node.index,
                key=entry.node.key,
                step_id=entry.node.step_id,
                name=entry.node.name,
                step_type=entry.node.type,
                kind=entry.node.kind,
                barrier_mode=entry.barrier,
                status=step_status,
                call_ids=list(entry.node.call_ids),
                task_names=list(entry.node.task_names),
                continue_on_failure=entry.node.continue_on_failure,
                target_plan=_target_plan(plans.get(entry.node.key)),
                condition=entry.node.condition,
                filter_result=(
                    filter_result(decided, limit=MAX_OVERVIEW_SAMPLES) if decided else None
                ),
                **task_counts(tasks).model_dump(),
            )
        )
    return WorkflowOverviewSegment(
        segment_id=group.segment_id,
        kind="calibration" if barrier == "none" else "barrier",
        barrier_reason=barrier,
        boundary=group.boundary,
        scheduling_policy=(
            group.scheduling_policy
            if execution is None
            else _first_text(note, NOTE_SCHEDULING_POLICY)
        ),
        execution_id=execution.execution_id if execution is not None else None,
        status=status,
        steps=steps,
        skipped_runs=_skipped_runs(note) if barrier == "none" else None,
        backend_change=(
            _backend_change(first.step, backend_name) if barrier == "hardware_mode" else None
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


def _skipped_runs(note: Mapping[str, Any]) -> SkippedRunsSummary | None:
    """The task runs the engine skipped, or None while it has recorded no account of them."""
    runtime = note.get(_RUNTIME_NOTE_KEY)
    counts = runtime.get("status_counts") if isinstance(runtime, Mapping) else None
    if not isinstance(runtime, Mapping) or not isinstance(counts, Mapping):
        return None
    skipped, excluded = counts.get("skipped", 0), runtime.get("excluded_ops", 0)
    if not isinstance(skipped, int) or not isinstance(excluded, int):
        return None
    return SkippedRunsSummary(excluded=excluded, after_failure=max(skipped - excluded, 0))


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
