"""Which dependencies stop an op when their op did not succeed, and which only order it.

A true data dependency (the op reads what another wrote), the earlier calls of its step and
a stopping barrier skip it when they fail. Overwriting what another op read
(write-after-read) or wrote without reading it (write-after-write) only orders it: it waits
for that op to end, however it ends, and runs as a serial V1 run would.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler
from qdash.workflow.core.dependencies import DependencyTracker

from .helpers import complete, line_device, op

if TYPE_CHECKING:
    from qdash.workflow.core import TaskRun

FREQ = ("0", "freq")


def engine_with(*ops: TaskRun) -> Scheduler:
    engine = Scheduler(line_device(2, mux_size=1), HardwareProfile("p", max_batch_size=1))
    engine.store.commit(FREQ, 5.0, at=0.0, source_op_id="database")
    engine.submit(ops)
    return engine


def run_next(engine: Scheduler, now: float, *, failed: tuple[str, ...] = ()) -> list[str]:
    """Dispatch what may start now and complete it, ``failed`` failing; the op IDs run."""
    ran: list[str] = []
    for batch in engine.dispatch(BatchPolicy(), now):
        complete(engine, batch, now + 0.5, failed=[o for o in batch.op_ids if o in failed])
        ran.extend(batch.op_ids)
    return ran


def test_the_tracker_tells_order_only_predecessors_apart() -> None:
    tracker = DependencyTracker()
    reader = op("amp", ["0"], reads=[FREQ], step="s1")
    writer = op("fine", ["0"], writes=[FREQ], step="s2")
    later_reader = op("check", ["0"], reads=[FREQ], step="s3")
    rewriter = op("again", ["0"], writes=[FREQ], step="s4")
    same_step = op("next", ["0"], step="s4", after=frozenset({"again"}))

    assert tracker.add(reader) == frozenset()
    # Write-after-read: ordered only.
    assert tracker.add(writer) == {"amp"} and tracker.order_only("fine") == {"amp"}
    # Read-after-write: a true data dependency.
    assert tracker.add(later_reader) == {"fine"} and tracker.order_only("check") == frozenset()
    # Write-after-write and write-after-read: ordered only.
    assert tracker.add(rewriter) == {"fine", "check"}
    assert tracker.order_only("again") == {"fine", "check"}
    # An earlier call of the step: it may stop the next one.
    assert tracker.add(same_step) == {"again"} and tracker.order_only("next") == frozenset()


def test_a_failed_reader_never_skips_the_later_writer_of_what_it_read() -> None:
    engine = engine_with(
        op("amp", ["0"], reads=[FREQ], step="s1"),
        op("fine", ["0"], writes=[FREQ], step="s2"),
    )
    # The writer waits for the reader to end first.
    assert [o.op_id for o in engine.ready_ops()] == ["amp"]

    assert run_next(engine, 0.0, failed=("amp",)) == ["amp"]

    assert engine.status("amp") == "failed" and engine.status("fine") == "ready"
    assert run_next(engine, 1.0) == ["fine"]
    assert engine.status("fine") == "succeeded"


def test_a_failed_writer_never_skips_a_later_blind_overwrite() -> None:
    engine = engine_with(
        op("first", ["0"], writes=[FREQ], step="s1"),
        op("second", ["0"], writes=[FREQ], step="s2"),
    )

    run_next(engine, 0.0, failed=("first",))
    run_next(engine, 1.0)

    assert (engine.status("first"), engine.status("second")) == ("failed", "succeeded")


def test_a_true_data_dependency_still_skips_on_failure() -> None:
    engine = engine_with(
        op("fine", ["0"], writes=[FREQ], step="s1"),
        op("check", ["0"], reads=[FREQ], step="s2"),
    )

    run_next(engine, 0.0, failed=("fine",))

    assert engine.status("check") == "skipped"
    assert "fine did not succeed" in engine.failure_reason("check")


def test_a_stopping_call_still_skips_the_later_calls_of_its_step() -> None:
    engine = engine_with(
        op("coarse", ["0"], step="s1", task="A"),
        op("fine", ["0"], step="s1", task="B", after=frozenset({"coarse"})),
    )

    run_next(engine, 0.0, failed=("coarse",))

    assert engine.status("fine") == "skipped"


def test_a_writer_ordered_after_a_skipped_reader_is_dispatched_and_runs() -> None:
    """Step 1: ``trigger`` fails, so the step's next call ``amp`` (it reads the frequency)
    is skipped. Step 2's ``fine`` overwrites the frequency: it only waited for ``amp``, so
    it becomes ready, is dispatched, runs and publishes, and step 3 reads its value."""
    engine = engine_with(
        op("trigger", ["0"], writes=[("0", "trig")], step="s1", task="Trigger"),
        op("amp", ["0"], reads=[FREQ], step="s1", task="Amp", after=frozenset({"trigger"})),
        op("fine", ["0"], writes=[FREQ], step="s2", task="Fine"),
        op("after", ["0"], reads=[FREQ], step="s3", task="After"),
    )

    assert run_next(engine, 0.0, failed=("trigger",)) == ["trigger"]
    # ``amp`` skipped; ``fine`` is ready (not finished): it has yet to run.
    assert engine.status("amp") == "skipped" and engine.status("fine") == "ready"
    assert engine.outputs("fine") == {}

    assert run_next(engine, 1.0) == ["fine"]
    assert engine.status("fine") == "succeeded" and engine.outputs("fine") == {FREQ: 1.0}
    record = engine.store.current(FREQ)
    assert record is not None and record.source_op_id == "fine" and record.value == 1.0
    assert run_next(engine, 2.0) == ["after"]
    assert engine.bound_inputs("after") == {FREQ: 1.0}
    assert engine.status("after") == "succeeded"


def test_an_ordering_barrier_after_a_skipped_op_is_finished_by_itself() -> None:
    barrier = op("barrier:1", [], step="barrier:1", task="__barrier__", roles=(),
                 on_failure="continue")  # fmt: skip
    engine = engine_with(
        op("trigger", ["0"], writes=[("0", "trig")], step="s1", task="Trigger"),
        op("amp", ["0"], step="s1", task="Amp", after=frozenset({"trigger"})),
        barrier,
    )

    run_next(engine, 0.0, failed=("trigger",))

    assert engine.status("amp") == "skipped" and engine.status("barrier:1") == "succeeded"
