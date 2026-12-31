"""Run a calibration spec's lowered segments, in order, on one execution session.

:func:`~qdash.workflow.planning.graph.lower_calibration_spec` turns a spec into
:class:`CalibrationSegment` plans and :class:`BarrierSegment` steps. :func:`run_segments`
runs them one after another: each calibration segment on the session, under its
``max_concurrency`` and the caps of its steps (``step_caps``); each barrier on the caller's
step runtime. A barrier that may have set
the hardware up (``explicit``, ``hardware_mode``) makes the next batch recreate the
backend's session; whatever a barrier wrote to the calibration database is read by the next
segment's own sync before it plans anything.

:func:`run_spec` lowers and runs a spec whose steps' targets come from target planners. After
each barrier (a filter that dropped qubits, a ConfigureAll) it plans every later step again on
what the run knows now (``replan`` gives the new :class:`PlanningContext`), so a two-qubit
step after a filter plans its couplings among the qubits that survived. The plan each step
ran with is recorded in its execution's note under ``target_plan``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.plugin_sdk import TargetPlan
from qdash.repository.calibration_state import CalibrationTarget
from qdash.workflow.core import TargetId
from qdash.workflow.core.operation import check_limit
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    lower_calibration_spec,
    plan_spec_targets,
    resolve_logical_graph,
    target_plan_summary,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from qdash.datamodel.calibration_spec import CalibrationSpec, LogicalWorkflowGraph
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.repository.calibration_state import RevisionedCalibrationStateStore
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.session import ExecutionSession, RunSummary
    from qdash.workflow.planning.graph import BarrierReason, ExecutionSegment, PlanningContext

__all__ = [
    "TARGET_PLAN_NOTE_KEY",
    "SegmentOutcome",
    "SegmentRunResult",
    "SpecRunResult",
    "calibration_state_from_store",
    "run_segments",
    "run_spec",
]

TARGET_PLAN_NOTE_KEY: Final = "target_plan"
"""Execution note key under which each step's target plan is recorded, by step key."""

# Barriers that may leave the hardware set up otherwise than the session holds it.
_HARDWARE_BARRIERS: frozenset[str] = frozenset({"explicit", "hardware_mode"})


@dataclass(frozen=True)
class SegmentOutcome:
    """What one segment did: a calibration segment's run ``summary``, or a barrier's
    ``barrier_reason`` and whatever its runner returned."""

    segment_id: str
    kind: Literal["calibration", "barrier"]
    step_ids: tuple[str, ...]
    summary: RunSummary | None = None
    barrier_reason: BarrierReason | None = None
    barrier_result: Any = None


@dataclass(frozen=True)
class SegmentRunResult:
    """The outcome of every segment, in run order."""

    outcomes: tuple[SegmentOutcome, ...]

    @property
    def failed_segments(self) -> tuple[str, ...]:
        """Calibration segments in which some op did not succeed or never ran."""
        return tuple(
            outcome.segment_id
            for outcome in self.outcomes
            if outcome.summary is not None and not outcome.summary.ok
        )

    @property
    def ok(self) -> bool:
        """Whether every op of every calibration segment succeeded."""
        return not self.failed_segments


@dataclass(frozen=True)
class SpecRunResult(SegmentRunResult):
    """The outcome of every segment of a spec, and the target plan each step ran with."""

    target_plans: Mapping[str, TargetPlan] = field(default_factory=dict)


def run_segments(
    segments: Sequence[ExecutionSegment],
    session: ExecutionSession,
    *,
    execution_factory: Callable[[CalibrationSegment], ExecutionRecord],
    barrier_runner: Callable[[BarrierSegment], Any] | None = None,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None = None,
    plan_digest: str | None = None,
) -> SegmentRunResult:
    """Run ``segments`` in order on ``session``, and report each one's outcome.

    A calibration segment runs its plan on ``session`` with the execution record
    ``execution_factory`` gives it, at most ``max_concurrency`` ops at once and, for each
    step its ``step_caps`` name, at most that step's cap of its ops. A barrier runs
    on ``barrier_runner``; after an ``explicit`` or ``hardware_mode`` one, even one that
    raised, the session's next batch recreates the backend's session. Nothing runs, and no
    barrier sets the hardware up, while workers of an interrupted run may still be
    measuring. A segment whose ops failed or never ran does not stop the next one (its
    outcome says so); an exception does, and no later segment runs. ``plan_digest`` is
    recorded with each op's planned call on its task result.

    Raises:
        ValueError: Before anything runs: some segment is a barrier and there is no
            ``barrier_runner``, or a calibration segment's ``max_concurrency`` or a step
            cap is not ``None`` or an int of at least 1.
        RuntimeError: Workers of an interrupted run are still finishing, before anything
            runs or before a barrier.
    """
    _check_runnable(segments, barrier_runner)
    session.ensure_idle()
    outcomes: list[SegmentOutcome] = []
    for segment in segments:
        if isinstance(segment, CalibrationSegment):
            record = execution_factory(segment)
            outcome = _run_calibration(segment, session, record, plan_digest)
        else:
            outcome = _run_barrier(segment, session, barrier_runner)
        _completed(outcomes, segment, outcome, on_segment_complete)
    return SegmentRunResult(tuple(outcomes))


def _run_calibration(
    segment: CalibrationSegment,
    session: ExecutionSession,
    record: ExecutionRecord,
    plan_digest: str | None,
) -> SegmentOutcome:
    """Run a calibration segment's plan on ``session``, in ``record``, under its
    ``max_concurrency`` and step caps."""
    summary = session.run(
        segment.plan,
        execution_record=record,
        max_concurrency=segment.max_concurrency,
        plan_digest=plan_digest,
        step_caps=segment.step_caps,
    )
    steps = tuple(node.key for node in segment.steps)
    return SegmentOutcome(segment.segment_id, "calibration", steps, summary=summary)


def _completed(
    outcomes: list[SegmentOutcome],
    segment: ExecutionSegment,
    outcome: SegmentOutcome,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None,
) -> None:
    """Keep ``segment``'s outcome, then tell ``on_segment_complete`` of it."""
    outcomes.append(outcome)
    if on_segment_complete is not None:
        on_segment_complete(segment, outcome)


def _check_runnable(
    segments: Sequence[ExecutionSegment], barrier_runner: Callable[[BarrierSegment], Any] | None
) -> None:
    for segment in segments:
        if isinstance(segment, BarrierSegment) and barrier_runner is None:
            raise ValueError(
                f"step {segment.node.key!r} is a {segment.reason} barrier, but no "
                "barrier_runner was given to run it"
            )
        if isinstance(segment, CalibrationSegment):
            check_limit(f"{segment.segment_id}: max_concurrency", segment.max_concurrency)
            for step_id, cap in segment.step_caps.items():
                check_limit(f"{segment.segment_id}: step {step_id!r} cap", cap)


def run_spec(
    spec: CalibrationSpec,
    session: ExecutionSession,
    *,
    planning: PlanningContext,
    task_registry: Mapping[str, type[BaseTask]],
    execution_factory: Callable[[CalibrationSegment], ExecutionRecord],
    step_targets: Mapping[str, Sequence[str]] | None = None,
    barrier_runner: Callable[[BarrierSegment], Any] | None = None,
    replan: Callable[[BarrierSegment, Any, PlanningContext], PlanningContext] | None = None,
    backend: BaseBackend | None = None,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None = None,
    plan_digest: str | None = None,
    retarget: Callable[[BarrierSegment, Any], Mapping[str, Sequence[str] | TargetPlan]]
    | None = None,
    graph: LogicalWorkflowGraph | None = None,
) -> SpecRunResult:
    """Lower ``spec`` with its steps' target plans and run it on ``session``, planning again
    after every barrier.

    Each scheduled step runs the targets its planner selects for ``planning`` (see
    :func:`~qdash.workflow.planning.graph.plan_spec_targets`); ``step_targets`` are the
    targets a step is given, by step key. A calibration segment runs as
    :func:`run_segments` runs it; before it runs, the plan of each of its steps is written to
    its execution's note under :data:`TARGET_PLAN_NOTE_KEY`, and from then on the step keeps
    that plan. After a barrier, ``replan(barrier, its result, planning)`` gives what the run
    knows now (the candidates a filter kept, the calibration it read again; ``None``: the
    same context), and every later step is planned and lowered again on it: a two-qubit step
    plans couplings only among the qubits that survived, and one with ``targets_from`` runs
    its source's committed plan less the couplings a filter dropped. A step not yet run whose
    manual rounds name a qubit a filter dropped is refused before it measures.
    ``plan_digest`` is recorded with each op's planned call on its task result. After a
    barrier, ``retarget(barrier, its result)`` may give later steps new targets by step key;
    a step it names takes them from then on. A :class:`~qdash.plugin_sdk.TargetPlan` in
    place of targets (a CR schedule's groups a barrier made, say) replaces the step's
    planner: its ordering groups run one after another, less the couplings on qubits a
    filter dropped.

    Raises:
        ValueError: Before anything runs, as :func:`run_segments` refuses its segments or
            as lowering and planning refuse the spec; or later, when planning again is.
        RuntimeError: Planning again changed which segments the spec runs, or workers of
            an interrupted run are still finishing.
    """
    lowering_backend = backend if backend is not None else session.backend
    given = dict(step_targets or {})
    assigned: dict[str, TargetPlan] = {}
    committed: dict[str, TargetPlan] = {}
    ran: set[str] = set()

    resolved_graph = resolve_logical_graph(spec, graph)

    def lower(
        context: PlanningContext,
        current_graph: LogicalWorkflowGraph,
    ) -> tuple[tuple[ExecutionSegment, ...], dict[str, TargetPlan]]:
        plans = plan_spec_targets(
            spec,
            planning=context,
            step_targets=given,
            task_registry=task_registry,
            fixed=committed,
            assigned=assigned,
            graph=current_graph,
        )
        lowered = lower_calibration_spec(
            spec,
            step_targets=given,
            task_registry=task_registry,
            backend=lowering_backend,
            planning=context,
            plans=plans,
            ran=ran,
            graph=current_graph,
        )
        return lowered, plans

    current = planning
    segments, plans = lower(current, resolved_graph)
    _check_runnable(segments, barrier_runner)
    session.ensure_idle()
    outcomes: list[SegmentOutcome] = []
    index = 0
    while index < len(segments):
        segment = segments[index]
        if isinstance(segment, CalibrationSegment):
            record = execution_factory(segment)
            chosen = {node.key: plans[node.key] for node in segment.steps if node.key in plans}
            if chosen:
                summary_by_step = {key: target_plan_summary(plan) for key, plan in chosen.items()}
                record.update_note(TARGET_PLAN_NOTE_KEY, summary_by_step)
            committed.update(chosen)
            outcome = _run_calibration(segment, session, record, plan_digest)
            ran.update(outcome.step_ids)
        else:
            outcome = _run_barrier(segment, session, barrier_runner)
            ran.add(segment.node.key)
            if retarget is not None:
                for key, found in retarget(segment, outcome.barrier_result).items():
                    if key in ran:
                        continue
                    if isinstance(found, TargetPlan):
                        assigned[key] = found
                        given.pop(key, None)
                    else:
                        given[key] = tuple(found)
                        assigned.pop(key, None)
            if replan is not None:
                current = replan(segment, outcome.barrier_result, current)
                resolved_graph = spec.logical_graph()
            else:
                resolved_graph = resolve_logical_graph(spec, resolved_graph)
            replanned, plans = lower(current, resolved_graph)
            _check_same_segments(segments, replanned)
            segments = replanned
        _completed(outcomes, segment, outcome, on_segment_complete)
        index += 1
    return SpecRunResult(tuple(outcomes), target_plans=dict(committed))


def _check_same_segments(
    before: Sequence[ExecutionSegment], after: Sequence[ExecutionSegment]
) -> None:
    """Refuse a plan that moved a barrier: segments are run by their place in the spec."""

    def shape(segments: Sequence[ExecutionSegment]) -> list[tuple[str, ...]]:
        return [
            (segment.node.key,)
            if isinstance(segment, BarrierSegment)
            else tuple(node.key for node in segment.steps)
            for segment in segments
        ]

    if shape(before) != shape(after):
        raise RuntimeError("planning the spec again changed the segments it runs")


def calibration_state_from_store(
    store: RevisionedCalibrationStateStore,
    *,
    project_id: str,
    chip_id: str,
    targets: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """The stored parameters of each of ``targets`` (qubits, or couplings such as ``"0-1"``),
    as a planner reads them (``{name: {"value": ..., "unit": ...}}``); a target with no
    record has none."""
    state: dict[str, dict[str, Any]] = {}
    for target in targets:
        kind = "coupling" if TargetId(target).kind == "coupling" else "qubit"
        stored = store.read_parameters(CalibrationTarget(project_id, chip_id, target, kind))
        if stored is not None and len(stored) > 0:
            state[target] = {name: dict(value) for name, value in stored.items()}
    return state


def _run_barrier(
    segment: BarrierSegment,
    session: ExecutionSession,
    barrier_runner: Callable[[BarrierSegment], Any] | None,
) -> SegmentOutcome:
    if barrier_runner is None:
        # Refused before any segment ran; kept for the type checker.
        raise ValueError(f"no barrier_runner for step {segment.node.key!r}")
    # A barrier step may set the hardware up: never while abandoned workers still measure.
    session.ensure_idle()
    try:
        result = barrier_runner(segment)
    finally:
        if segment.reason in _HARDWARE_BARRIERS:
            session.invalidate_hardware_session()
    key = segment.node.key
    return SegmentOutcome(
        key, "barrier", (key,), barrier_reason=segment.reason, barrier_result=result
    )
