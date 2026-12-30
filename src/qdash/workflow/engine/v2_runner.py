"""Run a calibration spec's lowered segments, in order, on one V2 execution session.

:func:`~qdash.workflow.engine.v2_graph.lower_calibration_spec` turns a spec into
:class:`CalibrationSegment` plans and :class:`BarrierSegment` steps. :func:`run_segments`
runs them one after another: each calibration segment on the session, under its
``max_concurrency``; each barrier on the caller's step runtime. A barrier that may have set
the hardware up (``explicit``, ``hardware_mode``) makes the next batch recreate the
backend's session; whatever a barrier wrote to the calibration database is read by the next
segment's own sync before it plans anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from qdash.workflow.engine.v2_graph import BarrierSegment, CalibrationSegment
from qdash.workflow.v2.model import check_limit

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.v2_bridge import V2ExecutionSession, V2RunSummary
    from qdash.workflow.engine.v2_graph import BarrierReason, ExecutionSegment

__all__ = ["SegmentOutcome", "V2SegmentRunResult", "run_segments"]

# Barriers that may leave the hardware set up otherwise than the session holds it.
_HARDWARE_BARRIERS: frozenset[str] = frozenset({"explicit", "hardware_mode"})


@dataclass(frozen=True)
class SegmentOutcome:
    """What one segment did: a calibration segment's run ``summary``, or a barrier's
    ``barrier_reason`` and whatever its runner returned."""

    segment_id: str
    kind: Literal["calibration", "barrier"]
    step_ids: tuple[str, ...]
    summary: V2RunSummary | None = None
    barrier_reason: BarrierReason | None = None
    barrier_result: Any = None


@dataclass(frozen=True)
class V2SegmentRunResult:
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


def run_segments(
    segments: Sequence[ExecutionSegment],
    session: V2ExecutionSession,
    *,
    execution_factory: Callable[[CalibrationSegment], ExecutionRecord],
    barrier_runner: Callable[[BarrierSegment], Any] | None = None,
    on_segment_complete: Callable[[ExecutionSegment, SegmentOutcome], None] | None = None,
) -> V2SegmentRunResult:
    """Run ``segments`` in order on ``session``, and report each one's outcome.

    A calibration segment runs its plan on ``session`` with the execution record
    ``execution_factory`` gives it, at most ``max_concurrency`` ops at once. A barrier runs
    on ``barrier_runner``; after an ``explicit`` or ``hardware_mode`` one, even one that
    raised, the session's next batch recreates the backend's session. Nothing runs, and no
    barrier sets the hardware up, while workers of an interrupted run may still be
    measuring. A segment whose ops failed or never ran does not stop the next one (its
    outcome says so); an exception does, and no later segment runs.

    Raises:
        ValueError: Before anything runs: some segment is a barrier and there is no
            ``barrier_runner``, or a calibration segment's ``max_concurrency`` is not
            ``None`` or an int of at least 1.
        RuntimeError: Workers of an interrupted run are still finishing, before anything
            runs or before a barrier.
    """
    for segment in segments:
        if isinstance(segment, BarrierSegment) and barrier_runner is None:
            raise ValueError(
                f"step {segment.node.key!r} is a {segment.reason} barrier, but no "
                "barrier_runner was given to run it"
            )
        if isinstance(segment, CalibrationSegment):
            check_limit(f"{segment.segment_id}: max_concurrency", segment.max_concurrency)
    session.ensure_idle()
    outcomes: list[SegmentOutcome] = []
    for segment in segments:
        if isinstance(segment, CalibrationSegment):
            summary = session.run(
                segment.plan,
                execution_record=execution_factory(segment),
                max_concurrency=segment.max_concurrency,
            )
            steps = tuple(node.key for node in segment.steps)
            outcome = SegmentOutcome(segment.segment_id, "calibration", steps, summary=summary)
        else:
            outcome = _run_barrier(segment, session, barrier_runner)
        outcomes.append(outcome)
        if on_segment_complete is not None:
            on_segment_complete(segment, outcome)
    return V2SegmentRunResult(tuple(outcomes))


def _run_barrier(
    segment: BarrierSegment,
    session: V2ExecutionSession,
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
