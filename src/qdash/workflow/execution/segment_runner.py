"""Run a calibration spec's lowered segments, in order, on one execution session.

:func:`~qdash.workflow.planning.graph.lower_calibration_spec` turns a spec into
:class:`CalibrationSegment` plans and :class:`BarrierSegment` steps. :func:`run_segments`
runs them one after another: each calibration segment, its filters and ``Barrier`` steps
included, on the session, under its ``max_concurrency`` and the caps of its steps
(``step_caps``); each barrier segment on the caller's step runtime. One that set the hardware
up itself (``hardware_mode``) makes the next batch recreate the backend's session; a
``Barrier`` step, which only orders ops, never does. Whatever a barrier segment wrote to the
calibration database is read by the next segment's own sync before it plans anything. After a
segment that left an op unrun or a qubit undecided, no later segment runs, calibration or
barrier: what that op or filter would have said is unknown, not a failure.

A filter may read steps of an earlier segment: their ops' outcomes are handed to the segment
it runs in (``CalibrationPlan.external_reads``).

:func:`run_spec` lowers and runs a spec whose steps' targets come from target planners. After
each barrier segment, and before a segment whose first step is to be planned on what the ones
before it left (``boundary="planning"``), it plans every later step again on what the run knows
now: the
candidates its filters kept and what ``replan`` adds to the :class:`PlanningContext`. So a
two-qubit step whose planner picks its couplings picks them among the qubits that survived.
A segment split off only for another scheduling policy (``boundary="policy"``) asks no planner:
it runs the targets already planned, less those a filter dropped since.
Nothing is planned again on what an unfinished segment left. The plan each step ran with is
recorded in its execution's note under ``target_plan``.

Splitting a spec into segments changes only when targets are chosen and what waits: an op whose input a failed
op of an earlier segment should have written is skipped all the same, past a ``planning``
barrier too, which calibrates nothing. Only a ``hardware_mode`` barrier, which may have
calibrated that input itself, lets its readers run again.

A calibration segment runs inside the Execution ``execution_factory`` opens for it, which
closes as the segment ends: completed, or as an error ended it. Once the segment ended, how it
ran is recorded there under ``runtime`` and what its filters decided under
``filter_results``, and any worker process never seen to end before the Execution closes.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.datamodel.step_record import NOTE_FILTER_RESULTS
from qdash.plugin_sdk import TargetPlan
from qdash.workflow.core import OpOutcome
from qdash.workflow.core.operation import check_limit
from qdash.workflow.core.scheduler import TERMINAL
from qdash.workflow.execution.freshness import UnconfirmedWorkerError
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    lower_calibration_spec,
    narrow_target_plans,
    plan_spec_targets,
    resolve_logical_graph,
    target_plan_summary,
)
from qdash.workflow.planning.registry import resolve_scheduling_policy

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
    from contextlib import AbstractContextManager

    from qdash.datamodel.calibration_spec import CalibrationSpec, LogicalWorkflowGraph
    from qdash.datamodel.step_record import FilterRecord
    from qdash.workflow.core import CalibrationPlan, GateDecision
    from qdash.workflow.core.operation import ParamKey
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.session import ExecutionSession, RunSummary
    from qdash.workflow.planning.graph import BarrierReason, ExecutionSegment, PlanningContext

__all__ = [
    "NOTE_RUNTIME_KEY",
    "TARGET_PLAN_NOTE_KEY",
    "SegmentOutcome",
    "SegmentRunResult",
    "SpecRunResult",
    "run_segments",
    "run_spec",
]

TARGET_PLAN_NOTE_KEY: Final = "target_plan"
"""Execution note key under which each step's target plan is recorded, by step key."""

NOTE_RUNTIME_KEY: Final = "runtime"
"""Execution note key of how a calibration segment ran (see
:meth:`~qdash.workflow.execution.session.RunSummary.runtime_note`): its batches, peak
concurrency, recreated sessions, worker processes, and scheduling policy."""

_KEEP_RESERVATION: Final = (
    "The run keeps its hardware reservation: check that each worker ended (its fence is "
    "no longer held, or its process is gone), then release the project's execution lock "
    "(POST /admin/execution-locks/{project_id}/release)"
)

logger = logging.getLogger(__name__)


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

    @property
    def excluded_ops(self) -> Mapping[str, GateDecision]:
        """The ops its filters left out (see :class:`RunSummary`)."""
        nothing: dict[str, GateDecision] = {}
        return nothing if self.summary is None else self.summary.excluded_ops

    @property
    def filter_results(self) -> Mapping[str, FilterRecord]:
        """What each of its filters decided, by step key, in step order."""
        nothing: dict[str, FilterRecord] = {}
        return nothing if self.summary is None else self.summary.filter_results


@dataclass(frozen=True)
class SegmentRunResult:
    """The outcome of every segment, in run order."""

    outcomes: tuple[SegmentOutcome, ...]

    @property
    def failed_segments(self) -> tuple[str, ...]:
        """Calibration segments in which some op no filter excluded did not succeed or
        never ran."""
        return tuple(
            outcome.segment_id
            for outcome in self.outcomes
            if outcome.summary is not None and not outcome.summary.ok
        )

    @property
    def ok(self) -> bool:
        """Whether every op no filter excluded succeeded."""
        return not self.failed_segments


@dataclass(frozen=True)
class SpecRunResult(SegmentRunResult):
    """The outcome of every segment of a spec, and the target plan each step ran with."""

    target_plans: Mapping[str, TargetPlan] = field(default_factory=dict)


def run_segments(
    segments: Sequence[ExecutionSegment],
    session: ExecutionSession,
    *,
    execution_factory: Callable[[CalibrationSegment], AbstractContextManager[ExecutionRecord]],
    barrier_runner: Callable[[BarrierSegment], Any] | None = None,
    barrier_outcomes: Callable[[CalibrationPlan], Mapping[str, OpOutcome]] | None = None,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None = None,
    plan_digest: str | None = None,
) -> SegmentRunResult:
    """Run ``segments`` in order on ``session``, and report each one's outcome.

    A calibration segment runs its plan on ``session`` in the Execution
    ``execution_factory`` opens for it, which stays open until ``on_segment_complete``
    returned, at most ``max_concurrency`` ops at once and, for each
    step its ``step_caps`` name, at most that step's cap of its ops. A barrier runs
    on ``barrier_runner``; after a ``hardware_mode`` one, even one that
    raised, the session's next batch recreates the backend's session. A filter that reads a
    step of an earlier segment gets how its ops ended; for the steps a barrier segment ran,
    ``barrier_outcomes(plan)`` says so, by op ID (an op in neither never ran on its target).
    An op that reads what a failed op of an earlier segment should have written is skipped as
    it would be in the same segment, unless a ``hardware_mode`` barrier ran in between.
    Nothing runs, and no
    barrier sets the hardware up, while workers of an interrupted run may still be
    measuring. A segment whose ops only failed does not stop the next one (its outcome says
    so). One that did not finish (see ``RunSummary.finished``) does, and so does an
    exception: no later segment runs. When nothing comes after it, its outcome is returned
    with what it left open. ``plan_digest`` is recorded with each op's planned call on its
    task result.

    Raises:
        UnconfirmedWorkerError: A worker process of a segment was never seen to end.
        ValueError: Before anything runs: some segment is a barrier and there is no
            ``barrier_runner``, or a calibration segment's ``max_concurrency`` or a step
            cap is not ``None`` or an int of at least 1.
        RuntimeError: A segment with more after it did not finish, or workers of an
            interrupted run are still finishing, before anything runs or before a barrier.
    """
    _check_runnable(segments, barrier_runner)
    session.ensure_idle()
    outcomes: list[SegmentOutcome] = []
    failed_inputs: frozenset[ParamKey] = frozenset()
    for segment in segments:
        _check_finished(outcomes, segment)
        if isinstance(segment, CalibrationSegment):
            with _segment_execution(segment, session, execution_factory) as record:
                prior = _prior_outcomes(segment.plan, outcomes, barrier_outcomes)
                outcome = _run_calibration(
                    segment, session, record, plan_digest, prior, failed_inputs
                )
                failed_inputs = _failed_inputs(segment, outcome, failed_inputs)
                _completed(outcomes, segment, outcome, on_segment_complete)
        else:
            outcome = _run_barrier(segment, session, barrier_runner)
            failed_inputs = _failed_inputs(segment, outcome, failed_inputs)
            _completed(outcomes, segment, outcome, on_segment_complete)
    return SegmentRunResult(tuple(outcomes))


@contextlib.contextmanager
def _segment_execution(
    segment: CalibrationSegment,
    session: ExecutionSession,
    execution_factory: Callable[[CalibrationSegment], AbstractContextManager[ExecutionRecord]],
) -> Generator[ExecutionRecord, None, None]:
    """``segment``'s Execution, open for the block.

    However the block stops (an error, an interrupt), the workers never seen to end are
    recorded on the Execution before it closes, so the terminal hooks and reconciliation, in
    other processes, keep the reservation too.
    """
    with execution_factory(segment) as record:
        try:
            yield record
        except BaseException:
            held = session.unconfirmed_worker_details()
            if held:
                try:
                    record.update_note(
                        UNCONFIRMED_WORKERS_NOTE_KEY,
                        {
                            batch_id: {"fence_path": fence, "reason": reason}
                            for batch_id, (fence, reason) in sorted(held.items())
                        },
                    )
                except Exception:
                    # The run still keeps its reservation, and the Execution still closes.
                    logger.exception("Workers never seen to end were not noted: %s", held)
            raise


def _prior_outcomes(
    plan: CalibrationPlan,
    outcomes: Iterable[SegmentOutcome],
    barrier_outcomes: Callable[[CalibrationPlan], Mapping[str, OpOutcome]] | None,
) -> dict[str, OpOutcome]:
    """How the ops ``plan``'s filters read from earlier segments ended, and what they
    measured: those of ``outcomes``, and of the steps barrier segments ran. An op that never
    ended has no outcome: it did not fail."""
    reads = frozenset(plan.external_reads)
    if not reads:
        return {}
    found = dict(barrier_outcomes(plan)) if barrier_outcomes is not None else {}
    for outcome in outcomes:
        for op in outcome.summary.op_results if outcome.summary is not None else ():
            if op.op_id in reads and op.status in TERMINAL:
                if op.unmeasured:
                    # As a filter of its own segment reads it: no result of its own.
                    found[op.op_id] = OpOutcome("delegated")
                    continue
                succeeded = op.status == "succeeded"
                found[op.op_id] = OpOutcome(
                    "succeeded" if succeeded else "failed", outputs=op.output
                )
    return {op_id: outcome for op_id, outcome in found.items() if op_id in reads}


def _failed_inputs(
    segment: ExecutionSegment, outcome: SegmentOutcome, before: frozenset[ParamKey]
) -> frozenset[ParamKey]:
    """The parameters whose last writer, in ``segment`` or (``before``) ahead of it, did not
    succeed, though its readers needed it to: always when the store refused its values, else
    unless it runs on past a failure (``on_failure="continue"``). An op nothing measured wrote
    nothing, so it changes none of them. A ``hardware_mode`` barrier may have calibrated any of
    them, so none is left after one; a ``planning`` barrier calibrates nothing."""
    if isinstance(segment, BarrierSegment):
        return frozenset() if segment.reason == "hardware_mode" else before
    plan, summary = segment.plan, outcome.summary
    if summary is None:
        return before
    results = {op.op_id: op for op in summary.op_results}
    failed = set(before)
    for op in plan.ops:
        if op.is_barrier or op.op_id in summary.excluded_ops:
            continue
        ended = results[op.op_id]
        if ended.unmeasured:
            continue
        if ended.status == "succeeded" or (
            ended.status in ("failed", "ambiguous")
            and op.on_failure == "continue"
            and not ended.unstored
        ):
            failed -= op.writes
        else:
            failed |= op.writes
    return frozenset(failed)


def _run_calibration(
    segment: CalibrationSegment,
    session: ExecutionSession,
    record: ExecutionRecord,
    plan_digest: str | None,
    prior_outcomes: Mapping[str, OpOutcome],
    failed_inputs: Collection[ParamKey] = (),
) -> SegmentOutcome:
    """Run a calibration segment's plan on ``session``, in ``record``, in the order of its
    scheduling policy and under its ``max_concurrency`` and step caps, and note how it ran and
    what its filters decided.

    Raises:
        UnconfirmedWorkerError: A worker process was never seen to end; it names each
            batch, its fence and why.
    """
    summary = session.run(
        segment.plan,
        execution_record=record,
        max_concurrency=segment.max_concurrency,
        plan_digest=plan_digest,
        step_caps=segment.step_caps,
        prior_outcomes=prior_outcomes,
        failed_inputs=failed_inputs,
        policy=resolve_scheduling_policy(segment.scheduling_policy),
    )
    held = session.unconfirmed_worker_details()
    if held:
        raise UnconfirmedWorkerError(held, action=_KEEP_RESERVATION)
    runtime = {**summary.runtime_note(), "scheduling_policy": segment.scheduling_policy}
    notes: dict[str, Any] = {NOTE_RUNTIME_KEY: runtime}
    if summary.filter_results:
        notes[NOTE_FILTER_RESULTS] = {
            key: result.model_dump(mode="json") for key, result in summary.filter_results.items()
        }
    for key, note in notes.items():
        try:
            record.update_note(key, note)
        except Exception:
            # The note only describes the run: failing to save it never fails the segment.
            logger.exception("The %s note of %s was not saved", key, record.execution_id)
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
    execution_factory: Callable[[CalibrationSegment], AbstractContextManager[ExecutionRecord]],
    step_targets: Mapping[str, Sequence[str]] | None = None,
    barrier_runner: Callable[[BarrierSegment], Any] | None = None,
    barrier_outcomes: Callable[[CalibrationPlan], Mapping[str, OpOutcome]] | None = None,
    replan: Callable[[PlanningContext], PlanningContext] | None = None,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None = None,
    plan_digest: str | None = None,
    retarget: Callable[[BarrierSegment, Any], Mapping[str, Sequence[str] | TargetPlan]]
    | None = None,
    graph: LogicalWorkflowGraph | None = None,
) -> SpecRunResult:
    """Lower ``spec`` with its steps' target plans and run it on ``session``, planning again
    after every barrier segment and at every planning boundary.

    Each scheduled step runs the targets its planner selects for ``planning`` (see
    :func:`~qdash.workflow.planning.graph.plan_spec_targets`); ``step_targets`` are the
    targets a step is given, by step key. A calibration segment runs as
    :func:`run_segments` runs it; before it runs, the plan of each of its steps is written to
    its execution's note under :data:`TARGET_PLAN_NOTE_KEY`, and from then on the step keeps
    that plan. The candidates are those the filters of the segments so far kept. After a
    barrier segment, and before a segment that a planning boundary starts, ``replan(planning)``
    adds what else the run knows now (the calibration it read
    again; ``None``: nothing), and every later step is planned and lowered again on it: a
    two-qubit step plans couplings only among the qubits that survived, and one with
    ``targets_from`` runs its source's committed plan less the couplings a filter dropped. A
    step after a barrier or planning boundary whose manual rounds name a qubit a filter dropped
    is refused before it measures; in the filter's own segment, and past a boundary only the
    scheduling policy made, that qubit is left out instead. Past such a policy boundary nothing is
    planned again: no planner and no ``replan`` is called, and every step keeps its targets but
    for those on a dropped qubit.
    ``plan_digest`` is recorded with each op's planned call on its task result, and
    ``barrier_outcomes`` is as in :func:`run_segments`. After a
    barrier segment, ``retarget(barrier, its result)`` may give later steps new targets by step key;
    a step it names takes them from then on. A :class:`~qdash.plugin_sdk.TargetPlan` in
    place of targets (a CR schedule's groups a barrier made, say) replaces the step's
    planner: its ordering groups run one after another, less the couplings on qubits a
    filter dropped.

    Raises:
        UnconfirmedWorkerError: As :func:`run_segments` raises it.
        ValueError: Before anything runs, as :func:`run_segments` refuses its segments or
            as lowering and planning refuse the spec; or later, when planning again is.
        RuntimeError: Planning again changed which segments the spec runs, a segment with
            more after it did not finish (see ``RunSummary.finished``), or workers of an
            interrupted run are still finishing.
    """
    given = dict(step_targets or {})
    assigned: dict[str, TargetPlan] = {}
    committed: dict[str, TargetPlan] = {}
    ran: set[str] = set()

    resolved_graph = resolve_logical_graph(spec, graph)

    def lower(
        plans: Mapping[str, TargetPlan],
        *,
        drop_from_rounds: bool = False,
        planned_late: Collection[str] | None = None,
    ) -> tuple[ExecutionSegment, ...]:
        return lower_calibration_spec(
            spec,
            step_targets=given,
            task_registry=session.task_registry,
            # Read each time: a barrier may have replaced it to change the layout.
            backend=session.backend,
            planning=current,
            plans=plans,
            ran=ran,
            graph=resolved_graph,
            drop_from_rounds=drop_from_rounds,
            planned_late=planned_late,
        )

    def plan_targets() -> dict[str, TargetPlan]:
        return plan_spec_targets(
            spec,
            planning=current,
            step_targets=given,
            fixed=committed,
            assigned=assigned,
            graph=resolved_graph,
        )

    current = planning

    def plan_again() -> tuple[tuple[ExecutionSegment, ...], dict[str, TargetPlan]]:
        nonlocal current, resolved_graph
        if replan is not None:
            current = replan(current)
        resolved_graph = resolve_logical_graph(spec, resolved_graph)
        new_plans = plan_targets()
        replanned = lower(new_plans, planned_late=planned_late)
        _check_same_segments(segments, replanned)
        return replanned, new_plans

    def drop_filtered() -> tuple[tuple[ExecutionSegment, ...], dict[str, TargetPlan]]:
        """The segments as planned, without what filters dropped since: no planner is asked."""
        kept = {**narrow_target_plans(plans, current.candidate_qids), **committed}
        narrowed = lower(kept, drop_from_rounds=True, planned_late=planned_late)
        _check_same_segments(segments, narrowed)
        return narrowed, kept

    plans = plan_targets()
    segments = lower(plans)
    # Settled once for the run: a planner may be costly to build, or fail, and a step that
    # already ran must not have its planner built again only to find where segments start.
    planned_late = frozenset(
        segment.steps[0].key
        for segment in segments
        if isinstance(segment, CalibrationSegment) and segment.boundary == "planning"
    )
    _check_runnable(segments, barrier_runner)
    session.ensure_idle()
    outcomes: list[SegmentOutcome] = []
    failed_inputs: frozenset[ParamKey] = frozenset()
    index = 0
    while index < len(segments):
        segment = segments[index]
        _check_finished(outcomes, segment)
        if isinstance(segment, CalibrationSegment) and segment.boundary is not None:
            segments, plans = plan_again() if segment.boundary == "planning" else drop_filtered()
            segment = segments[index]
        if isinstance(segment, CalibrationSegment):
            chosen = {node.key: plans[node.key] for node in segment.steps if node.key in plans}
            with _segment_execution(segment, session, execution_factory) as record:
                if chosen:
                    record.update_note(
                        TARGET_PLAN_NOTE_KEY,
                        {key: target_plan_summary(plan) for key, plan in chosen.items()},
                    )
                committed.update(chosen)
                prior = _prior_outcomes(segment.plan, outcomes, barrier_outcomes)
                outcome = _run_calibration(
                    segment, session, record, plan_digest, prior, failed_inputs
                )
                ran.update(outcome.step_ids)
                failed_inputs = _failed_inputs(segment, outcome, failed_inputs)
                summary = outcome.summary
                if summary is not None and summary.filter_results and summary.finished:
                    # Each filter decided on what the ones before it kept.
                    last = list(summary.filter_results.values())[-1]
                    current = replace(current, candidate_qids=frozenset(last.eligible_qids))
                _completed(outcomes, segment, outcome, on_segment_complete)
        else:
            outcome = _run_barrier(segment, session, barrier_runner)
            failed_inputs = _failed_inputs(segment, outcome, failed_inputs)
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
            segments, plans = plan_again()
            _completed(outcomes, segment, outcome, on_segment_complete)
        index += 1
    return SpecRunResult(tuple(outcomes), target_plans=dict(committed))


def _check_finished(outcomes: Sequence[SegmentOutcome], segment: ExecutionSegment) -> None:
    """Refuse to go on to ``segment`` when the one before it, the last of ``outcomes``, left
    ops or filters open. Ops that failed are no reason to."""
    if not outcomes:
        return
    before = outcomes[-1]
    if before.summary is None or before.summary.finished:
        return
    nodes = (segment.node,) if isinstance(segment, BarrierSegment) else segment.steps
    steps = ", ".join(repr(node.key) for node in nodes)
    raise RuntimeError(
        f"{before.segment_id} did not finish, so step {steps} cannot run: "
        f"{before.summary.left_open()}"
    )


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
        if segment.reason == "hardware_mode":
            session.invalidate_hardware_session()
    key = segment.node.key
    return SegmentOutcome(
        key, "barrier", (key,), barrier_reason=segment.reason, barrier_result=result
    )
