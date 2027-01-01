"""Filters and explicit barriers in a plan, as the scheduler runs them, target by target."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.core import (
    BatchPolicy,
    CalibrationPlan,
    ConditionGate,
    HardwareProfile,
    OpOutcome,
    PlanBuilder,
    Scheduler,
    TaskCall,
    TaskSpec,
)

from .helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

SPECS = {
    "Freq": TaskSpec("Freq", writes=("freq",)),
    "T1": TaskSpec("T1", writes=("t1",)),
    # Reads nothing another task writes, so only a gate or a barrier can hold it back.
    "Free": TaskSpec("Free", writes=("free",)),
    "Amp": TaskSpec("Amp", reads=("freq",), writes=("amp",)),
    "CR": TaskSpec("CR", writes=("cr",)),
    # Refines the frequency the amplitude was measured at.
    "Refine": TaskSpec("Refine", reads=("amp", "freq"), writes=("freq",)),
    "Echo": TaskSpec("Echo", reads=("amp",), writes=("t2",)),
}
QUBITS = ("0", "1", "2", "3")


class Run:
    """A plan driven batch by batch: ``end`` completes the ops of a running batch."""

    def __init__(
        self, plan: CalibrationPlan, *, prior: Mapping[str, OpOutcome] | None = None
    ) -> None:
        self.plan = plan
        self.engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=1))
        self.ran: list[str] = []
        self.now = 0.0
        self.engine.submit(plan.ops, gates=plan.gates, prior_outcomes=prior)

    def start(self) -> set[str]:
        """Start what may start, and return everything on the hardware."""
        for batch in self.engine.dispatch(BatchPolicy(), self.now):
            self.ran.extend(batch.op_ids)
        return {op.op_id for op in self.plan.ops if self.engine.status(op.op_id) == "running"}

    def end(
        self,
        op_id: str,
        *,
        outputs: Mapping[str, Any] | None = None,
        failed: bool = False,
        ambiguous: bool = False,
    ) -> None:
        self.now += 1.0
        state = self.engine.state(op_id)
        assert state is not None and state.batch_id is not None
        if failed:
            outcome = OpOutcome("failed", error="no signal")
        else:
            outcome = OpOutcome(
                "succeeded", published=dict.fromkeys(state.op.writes, 1.0), outputs=outputs or {}
            )
        self.engine.complete_batch(state.batch_id, {op_id: outcome}, self.now, ambiguous=ambiguous)

    def finish(
        self,
        *,
        failed: Collection[str] = (),
        outputs: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> Run:
        while running := self.start():
            for op_id in sorted(running):
                self.end(op_id, failed=op_id in failed, outputs=(outputs or {}).get(op_id))
        assert self.engine.is_done
        return self

    def status(self, *op_ids: str) -> list[str]:
        return [self.engine.status(op_id) for op_id in op_ids]


def step(builder: PlanBuilder, step_id: str, task: str, sites: Collection[str] = QUBITS) -> None:
    builder.add_sites(step_id, tuple(sites), [TaskCall(task)])


def status_filter(builder: PlanBuilder, filter_id: str, source: str, *calls: str) -> None:
    builder.add_filter(filter_id, kind="status", source_step=source, source_calls=calls)


def t1_filter(
    builder: PlanBuilder, filter_id: str = "good", source: str = "s1", threshold: float = 10.0
) -> None:
    builder.add_filter(
        filter_id,
        kind="metric",
        source_step=source,
        source_calls=("T1",),
        call_id="T1",
        metric="t1",
        threshold=threshold,
    )


def reasons(run: Run) -> dict[str, str]:
    return {op_id: decision.reason for op_id, decision in run.engine.excluded_ops.items()}


# --- OneQubit, filter, OneQubit -------------------------------------------------------------


def one_filter_one() -> CalibrationPlan:
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    status_filter(builder, "ok", "s1", "Freq")
    step(builder, "s2", "Free")
    return builder.build(SPECS)


def test_a_qubit_that_passes_goes_on_while_the_others_still_measure() -> None:
    run = Run(one_filter_one())
    assert run.start() == {f"s1:Freq@{q}" for q in QUBITS}

    run.end("s1:Freq@2")

    # Qubit 2 is decided, and runs on, alone.
    decisions = run.engine.gate_decisions()
    assert {d.target: d.state for d in decisions.values()} == {
        "0": "pending",
        "1": "pending",
        "2": "eligible",
        "3": "pending",
    }
    assert "s2:Free@2" in run.start()
    assert run.status("s2:Free@0", "s2:Free@1", "s2:Free@3") == ["pending"] * 3


def test_a_qubit_that_fails_is_left_out_at_once_and_never_touches_the_hardware() -> None:
    run = Run(one_filter_one())
    run.start()

    run.end("s1:Freq@1", failed=True)

    # In the step that ended its measurement, not when the others end.
    assert run.status("s2:Free@1", "s2:Free@0") == ["skipped", "pending"]
    assert reasons(run) == {"s2:Free@1": "s1:Freq@1 failed"}
    run.finish()
    assert "s2:Free@1" not in run.ran
    assert run.status(*(f"s2:Free@{q}" for q in "023")) == ["succeeded"] * 3
    state = run.engine.state("s2:Free@1")
    assert state is not None and state.attempts == 0 and state.batch_id is None
    assert run.engine.failure_reason("s2:Free@1") == "excluded by ok@1: s1:Freq@1 failed"


def test_an_ambiguous_measurement_does_not_pass() -> None:
    run = Run(one_filter_one())
    run.start()

    run.end("s1:Freq@0", ambiguous=True)

    assert reasons(run) == {"s2:Free@0": "s1:Freq@0 ambiguous"}


def test_an_exclusion_is_told_apart_from_a_skip_after_a_failure() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    step(builder, "amp", "Amp")
    status_filter(builder, "ok", "amp", "Amp")
    step(builder, "s3", "Free")
    run = Run(builder.build(SPECS)).finish(failed=["s1:Freq@0"])

    # Amplitude follows the failure; only what is past the filter is excluded by it.
    assert run.status("amp:Amp@0", "s3:Free@0") == ["skipped", "skipped"]
    assert list(run.engine.excluded_ops) == ["s3:Free@0"]
    assert run.engine.failure_reason("amp:Amp@0") == "skipped: s1:Freq@0 did not succeed"
    assert [e.op_ids for e in run.engine.events.of_kind("skipped")] == [("amp:Amp@0",)]
    assert [e.op_ids for e in run.engine.events.of_kind("excluded")] == [("s3:Free@0",)]


def test_a_later_step_of_an_excluded_qubit_is_excluded_by_the_filter_too() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1")
    t1_filter(builder)
    step(builder, "s2", "Freq")
    # It reads what the excluded op would have written: the filter is still the reason.
    step(builder, "s3", "Amp")
    outputs = {f"s1:T1@{q}": {"t1": 50.0 if q != "3" else 1.0} for q in QUBITS}
    run = Run(builder.build(SPECS)).finish(outputs=outputs)

    low = "metric t1 = 1.0 < threshold 10.0"
    assert reasons(run) == {"s2:Freq@3": low, "s3:Amp@3": low}
    assert run.engine.counts()["succeeded"] == 10


def test_a_filter_sees_every_call_of_its_step_and_what_it_skipped() -> None:
    builder = PlanBuilder()
    builder.add_sites("s1", ("0", "1"), [TaskCall("Freq"), TaskCall("T1")])
    status_filter(builder, "ok", "s1", "Freq", "T1")
    builder.add_filter(
        "freq_only", kind="status", source_step="s1", source_calls=("Freq", "T1"), call_id="Freq"
    )
    step(builder, "s2", "Free", ("0", "1"))
    plan = builder.build(SPECS)
    gates = {gate.gate_id: gate for gate in plan.gates}
    assert gates["ok@0"].op_ids == ("s1:Freq@0", "s1:T1@0")
    assert gates["freq_only@0"].op_ids == ("s1:Freq@0",)

    run = Run(plan).finish(failed=["s1:T1@0", "s1:Freq@1"])

    decided = {k: (d.state, d.reason) for k, d in run.engine.gate_decisions().items()}
    assert decided == {
        "ok@0": ("excluded", "s1:T1@0 failed"),
        "ok@1": ("excluded", "s1:Freq@1 failed"),
        "freq_only@0": ("eligible", ""),
        "freq_only@1": ("excluded", "s1:Freq@1 failed"),
    }


# --- Explicit barriers around filters -------------------------------------------------------


def test_a_barrier_before_a_filter_decides_every_qubit_together() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    builder.barrier(on_failure="continue")
    status_filter(builder, "ok", "s1", "Freq")
    step(builder, "s2", "Free")
    run = Run(builder.build(SPECS))
    run.start()

    for qid in "012":
        run.end(f"s1:Freq@{qid}", failed=qid == "0")
        assert {d.state for d in run.engine.gate_decisions().values()} == {"pending"}
        assert not any(op_id.startswith("s2") for op_id in run.start())
    run.end("s1:Freq@3")

    states = [d.state for d in run.engine.gate_decisions().values()]
    assert states == ["excluded", "eligible", "eligible", "eligible"]
    assert run.start() == {"s2:Free@1", "s2:Free@2", "s2:Free@3"}


def test_a_barrier_after_a_filter_lets_each_qubit_be_decided_but_starts_them_together() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    status_filter(builder, "ok", "s1", "Freq")
    builder.barrier(on_failure="continue")
    step(builder, "s2", "Free")
    run = Run(builder.build(SPECS))
    run.start()

    run.end("s1:Freq@0", failed=True)
    run.end("s1:Freq@1")

    decisions = run.engine.gate_decisions()
    assert (decisions["ok@0"].state, decisions["ok@1"].state) == ("excluded", "eligible")
    assert run.status("s2:Free@0", "s2:Free@1") == ["skipped", "pending"]
    run.end("s1:Freq@2")
    assert run.start() == {"s1:Freq@3"}
    run.end("s1:Freq@3")
    assert run.start() == {"s2:Free@1", "s2:Free@2", "s2:Free@3"}


@pytest.mark.parametrize(
    "between", [("filter",), ("barrier", "filter"), ("filter", "barrier")], ids="-".join
)
def test_what_a_filter_leaves_out_is_excluded_wherever_a_barrier_stands(
    between: tuple[str, ...],
) -> None:
    """``s2`` and ``s3`` read what ``s1`` failed to publish on qubit 3, so its failure alone
    skips them there, before a barrier lets the filter decide."""
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    for entry in between:
        if entry == "barrier":
            builder.barrier(on_failure="continue")
        else:
            status_filter(builder, "ok", "s1", "Freq")
    step(builder, "s2", "Amp")
    step(builder, "s3", "Amp")

    run = Run(builder.build(SPECS)).finish(failed={"s1:Freq@3"})

    assert reasons(run) == dict.fromkeys(("s2:Amp@3", "s3:Amp@3"), "s1:Freq@3 failed")
    assert run.engine.counts()["skipped"] == 2
    assert run.engine.failure_reason("s2:Amp@3") == "excluded by ok@3: s1:Freq@3 failed"


def test_what_a_failure_skips_before_a_filter_passes_stays_a_failure() -> None:
    """The filter reads the first call alone, which succeeded; the second one did not."""
    builder = PlanBuilder()
    builder.add_sites("s1", QUBITS, [TaskCall("T1"), TaskCall("Freq")])
    builder.barrier(on_failure="continue")
    t1_filter(builder)
    step(builder, "s2", "Amp")

    outputs = {f"s1:T1@{q}": {"t1": 50.0} for q in QUBITS}
    run = Run(builder.build(SPECS)).finish(failed={"s1:Freq@3"}, outputs=outputs)

    assert run.status("s2:Amp@2", "s2:Amp@3") == ["succeeded", "skipped"]
    assert reasons(run) == {}


def test_a_barrier_makes_no_failure_global_and_keeps_every_exclusion() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1")
    t1_filter(builder)
    step(builder, "s2", "Freq")
    builder.barrier(on_failure="continue")
    step(builder, "s3", "Amp")
    outputs = {f"s1:T1@{q}": {"t1": 50.0 if q != "3" else 1.0} for q in QUBITS}

    run = Run(builder.build(SPECS)).finish(outputs=outputs, failed=["s2:Freq@1"])

    assert run.status("barrier:1") == ["succeeded"]
    assert run.status(*(f"s3:Amp@{q}" for q in QUBITS)) == [
        "succeeded",
        # Qubit 1's own failure, and qubit 3's exclusion, hold past the barrier.
        "skipped",
        "succeeded",
        "skipped",
    ]
    assert list(run.engine.excluded_ops) == ["s2:Freq@3", "s3:Amp@3"]


@pytest.mark.parametrize("barriers", [1, 3], ids=["one", "consecutive"])
def test_barriers_with_nothing_before_or_after_them_end_by_themselves(barriers: int) -> None:
    builder = PlanBuilder()
    for _ in range(barriers):
        builder.barrier(on_failure="continue")
    step(builder, "s1", "Freq")
    for _ in range(barriers):
        builder.barrier(on_failure="continue")

    run = Run(builder.build(SPECS)).finish(failed=["s1:Freq@0"])

    assert run.engine.counts()["succeeded"] == 3 + 2 * barriers
    assert run.engine.counts()["failed"] == 1


def test_a_plan_of_barriers_alone_is_done_at_once() -> None:
    plan = PlanBuilder().barrier(on_failure="continue").barrier(on_failure="continue").build({})

    assert Run(plan).engine.is_done


def test_a_barrier_adds_one_edge_per_op_around_it_not_one_per_pair() -> None:
    def edges(n: int) -> int:
        builder = PlanBuilder()
        sites = tuple(str(q) for q in range(n))
        step(builder, "s1", "Freq", sites)
        status_filter(builder, "ok", "s1", "Freq")
        builder.barrier(on_failure="continue")
        step(builder, "s2", "Free", sites)
        plan = builder.build(SPECS)
        reads = sum(len(gate.reads) for gate in plan.gates)
        needs = sum(len(op.gate_ids) for op in plan.ops)
        assert (reads, needs) == (n, n)
        return sum(len(preds) for preds in plan.dependencies.values())

    assert [edges(n) for n in (10, 100, 1000)] == [20, 200, 2000]


# --- Consecutive, terminal and empty filters ------------------------------------------------


def test_consecutive_filters_must_all_pass() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1")
    status_filter(builder, "ok", "s1", "T1")
    t1_filter(builder)
    step(builder, "s2", "Free")
    plan = builder.build(SPECS)
    assert [op.gate_ids for op in plan.ops if op.op_id == "s2:Free@0"] == [("ok@0", "good@0")]
    outputs = {"s1:T1@1": {"t1": 1.0}, "s1:T1@2": {"t1": 99.0}, "s1:T1@3": {"t1": 99.0}}

    run = Run(plan).finish(outputs=outputs, failed=["s1:T1@0"])

    assert run.engine.excluded_ops["s2:Free@0"].filter_id == "ok"
    assert run.engine.excluded_ops["s2:Free@1"].filter_id == "good"
    assert run.status("s2:Free@2", "s2:Free@3") == ["succeeded"] * 2


def test_a_terminal_filter_still_decides_every_qubit() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1")
    t1_filter(builder)
    plan = builder.build(SPECS)
    assert not any(op.gate_ids for op in plan.ops)
    [planned] = plan.filters
    assert (planned.filter_id, planned.targets, planned.source_call_id) == ("good", QUBITS, "T1")

    outputs = {f"s1:T1@{q}": {"t1": 9.0 + int(q)} for q in QUBITS}
    run = Run(plan).finish(outputs=outputs)

    assert [d.state for d in run.engine.gate_decisions().values()] == [
        "excluded",
        "eligible",
        "eligible",
        "eligible",
    ]
    assert run.engine.excluded_ops == {}


def test_a_qubit_the_step_did_not_run_on_does_not_pass() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "Freq", ("0", "1"))
    status_filter(builder, "ok", "s1", "Freq")
    step(builder, "s2", "Free")

    run = Run(builder.build(SPECS))

    # Nothing to wait for, so they are left out before anything runs.
    missing = "no result for target"
    assert reasons(run) == {"s2:Free@2": missing, "s2:Free@3": missing}
    assert run.finish().status("s2:Free@0", "s2:Free@1") == ["succeeded"] * 2


# --- Metrics come from this run alone -------------------------------------------------------


def test_a_call_that_publishes_nothing_is_still_filtered_by_what_it_measured() -> None:
    builder = PlanBuilder()
    builder.add_sites("s1", ("0", "1"), [TaskCall("T1", update_params=False)])
    t1_filter(builder)
    step(builder, "s2", "Free", ("0", "1"))
    plan = builder.build(SPECS)
    run = Run(plan).finish(outputs={"s1:T1@0": {"t1": 50.0}, "s1:T1@1": {"t1": 5.0}})

    assert run.status("s2:Free@0", "s2:Free@1") == ["succeeded", "skipped"]
    assert run.engine.store.current(("0", "t1")) is None


def test_a_missing_metric_never_falls_back_to_the_stored_value() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1", ("0",))
    t1_filter(builder)
    step(builder, "s2", "Free", ("0",))
    run = Run(builder.build(SPECS))
    run.engine.store.commit(("0", "t1"), 500.0, at=0.0, source_op_id="database")
    run.start()

    # It published a value too, but reported no output by that name.
    run.end("s1:T1@0", outputs={"t2": 99.0})

    assert reasons(run) == {"s2:Free@0": "missing metric t1"}


# --- Couplings ------------------------------------------------------------------------------


def test_a_coupling_needs_both_its_qubits_to_pass() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "Freq")
    status_filter(builder, "ok", "s1", "Freq")
    step(builder, "cr", "CR", ("0-1", "2-3"))
    plan = builder.build(SPECS)
    gate_ids = {op.op_id: op.gate_ids for op in plan.ops}
    assert gate_ids["cr:CR@0-1"] == ("ok@0", "ok@1")
    run = Run(plan)
    run.start()

    run.end("s1:Freq@2")
    assert run.status("cr:CR@2-3") == ["pending"]
    run.end("s1:Freq@3")
    # Its qubits passed: it does not wait for the other pair's.
    assert "cr:CR@2-3" in run.start()
    run.end("s1:Freq@1", failed=True)
    # One qubit is enough to leave the pair out, before the other one even ends.
    assert run.status("cr:CR@0-1", "s1:Freq@0") == ["skipped", "running"]
    run.end("s1:Freq@0")
    assert reasons(run) == {"cr:CR@0-1": "s1:Freq@1 failed"}


# --- Earlier plans of the run ---------------------------------------------------------------


def reads_an_earlier_plan() -> CalibrationPlan:
    builder = PlanBuilder()
    builder.add_filter(
        "good",
        kind="metric",
        source_step="s1",
        source_calls=("T1",),
        metric="t1",
        threshold=10.0,
        metric_call="T1",
        metric_outputs=("t1",),
    )
    step(builder, "s2", "Free")
    return builder.build(SPECS)


def test_a_filter_may_read_what_an_earlier_plan_of_the_run_measured() -> None:
    plan = reads_an_earlier_plan()
    assert plan.external_reads == tuple(f"s1:T1@{q}" for q in QUBITS)
    prior = {
        "s1:T1@0": OpOutcome("succeeded", outputs={"t1": 50.0}),
        "s1:T1@1": OpOutcome("succeeded", outputs={"t1": 5.0}),
        "s1:T1@2": OpOutcome("failed", error="no signal"),
    }

    run = Run(plan, prior=prior)

    assert reasons(run) == {
        "s2:Free@1": "metric t1 = 5.0 < threshold 10.0",
        "s2:Free@2": "s1:T1@2 failed",
        "s2:Free@3": "no result for target",
    }
    assert run.start() == {"s2:Free@0"}


def test_a_read_nobody_accounts_for_is_refused() -> None:
    plan = reads_an_earlier_plan()

    with pytest.raises(ValueError, match=r"gates read ops .*'s1:T1@0'"):
        Run(plan)
    with pytest.raises(ValueError, match="prior outcomes name ops of this run's plan"):
        Run(plan, prior={"s2:Free@0": OpOutcome("succeeded")})


def test_an_input_an_earlier_plan_failed_to_produce_holds_back_its_readers() -> None:
    builder = PlanBuilder()
    step(builder, "first", "Amp", ("0", "1"))
    step(builder, "fresh", "Freq", ("0",))
    step(builder, "second", "Amp", ("0", "1"))
    plan = builder.build(SPECS)
    engine = scheduler()

    engine.submit(plan.ops, failed_inputs=[("0", "freq")])

    # An op of this plan that writes the input makes up for it.
    assert {op.op_id for op in plan.ops if engine.status(op.op_id) == "skipped"} == {"first:Amp@0"}
    assert engine.excluded_ops == {}


# --- Submission -----------------------------------------------------------------------------


def gate(gate_id: str, *op_ids: str) -> ConditionGate:
    return ConditionGate(gate_id, "f", "0", "status", op_ids)


def scheduler() -> Scheduler:
    return Scheduler(line_device(4, mux_size=1), HardwareProfile("p", max_batch_size=1))


def test_a_gate_that_could_never_be_decided_is_refused_and_changes_nothing() -> None:
    engine = scheduler()
    first, second = op("a", ["0"]), op("b", ["0"], gate_ids=("g",))

    with pytest.raises(ValueError, match="needs unknown gate 'g'"):
        engine.submit([first, second])
    # It reads an op that only comes after the one it gates: neither could ever run.
    with pytest.raises(ValueError, match="reads \\['a'\\], not submitted before it"):
        engine.submit([second, first], gates=[gate("g", "a")])
    with pytest.raises(ValueError, match="reads \\['b'\\], not submitted before it"):
        engine.submit([first, second], gates=[gate("g", "b")])
    with pytest.raises(ValueError, match="already submitted or repeat"):
        engine.submit([first, second], gates=[gate("g", "a"), gate("g", "a")])
    assert engine.ops() == () and engine.gate_decisions() == {}

    engine.submit([first, second], gates=[gate("g", "a")])
    with pytest.raises(ValueError, match="already submitted or repeat"):
        engine.submit([op("c", ["1"])], gates=[gate("g", "a")])


def test_a_barrier_carries_no_gate() -> None:
    barrier = next(iter(PlanBuilder().barrier(on_failure="continue").build({}).ops))

    with pytest.raises(ValueError, match="no gate applies"):
        replace(barrier, gate_ids=("g",))


def test_an_op_submitted_after_its_gate_was_decided_follows_the_decision() -> None:
    engine = scheduler()
    engine.submit([op("a", ["0"]), op("b", ["1"])], gates=[gate("good", "a"), gate("bad", "b")])
    for batch in engine.dispatch(BatchPolicy(), 0.0):
        outcome = OpOutcome("failed" if "b" in batch.op_ids else "succeeded")
        engine.complete_batch(batch.batch_id, dict.fromkeys(batch.op_ids, outcome), 1.0)

    engine.submit([op("c", ["0"], gate_ids=("good",)), op("d", ["1"], gate_ids=("bad",))], 1.0)

    assert (engine.status("c"), engine.status("d")) == ("ready", "skipped")


def test_refreshing_a_key_read_past_a_gate_never_closes_a_cycle() -> None:
    engine = scheduler()
    freq = ("0", "freq")
    check = op("check", ["0"], reads=[freq])
    gated = op("gated", ["0"], writes=[freq], step="s2", gate_ids=("ok",))
    engine.submit([check, gated], gates=[gate("ok", "check")])

    # It replaces a value ``check`` reads, and ``gated``, which waits for ``check``, rewrites it.
    engine.submit([op("again", ["0"], writes=[freq], step="r")], refresh=True)

    ran: list[str] = []
    now = 0.0
    while batches := engine.dispatch(BatchPolicy(), now):
        now += 1.0
        for batch in batches:
            ran += batch.op_ids
            published = {key: 1.0 for run in batch.ops for key in run.writes}
            outcome = OpOutcome("succeeded", published=published)
            engine.complete_batch(batch.batch_id, dict.fromkeys(batch.op_ids, outcome), now)
    assert engine.is_done
    assert set(ran) == {"check", "gated", "again"}
    assert ran.index("check") < ran.index("gated")


# --- Plans ----------------------------------------------------------------------------------


def test_the_digest_covers_filters_and_stays_the_same_without_them() -> None:
    def build(threshold: float | None) -> CalibrationPlan:
        builder = PlanBuilder()
        step(builder, "s1", "T1")
        if threshold is not None:
            t1_filter(builder, threshold=threshold)
        return builder.build(SPECS)

    plain = build(None)
    assert build(10.0).digest == build(10.0).digest
    assert len({plain.digest, build(10.0).digest, build(20.0).digest}) == 3
    assert "gate_ids" not in plain.ops[0].to_json()
    assert plain.gates == () and plain.filters == () and plain.external_reads == ()


def test_a_filter_is_named_once_and_reads_a_call_its_step_has() -> None:
    builder = PlanBuilder()
    step(builder, "s1", "T1")
    t1_filter(builder)

    with pytest.raises(ValueError, match="filter 'good' is already in the recipe"):
        t1_filter(builder)
    with pytest.raises(ValueError, match="reads call 'T2', not one of"):
        builder.add_filter(
            "other", kind="status", source_step="s1", source_calls=("T1",), call_id="T2"
        )
    with pytest.raises(ValueError, match="reads 't1' from call 'T2', not one of"):
        builder.add_filter(
            "other",
            kind="metric",
            source_step="s1",
            source_calls=("T1",),
            metric="t1",
            threshold=1.0,
            metric_call="T2",
        )


def test_deciding_gates_takes_work_in_proportion_to_what_they_read() -> None:
    """Each op ends once and wakes only the gates that read it, however many there are."""
    n = 400
    sites = tuple(str(q) for q in range(n))
    builder = PlanBuilder()
    step(builder, "s1", "Freq", sites)
    status_filter(builder, "ok", "s1", "Freq")
    step(builder, "s2", "Free", sites)
    plan = builder.build(SPECS)
    engine = Scheduler(line_device(n, mux_size=1), HardwareProfile("p", max_batch_size=1))
    engine.submit(plan.ops, gates=plan.gates)
    now = 0.0
    while batches := engine.dispatch(BatchPolicy(), now):
        now += 1.0
        for batch in batches:
            published = {key: 1.0 for run in batch.ops for key in run.writes}
            outcome = OpOutcome("succeeded", published=published)
            engine.complete_batch(batch.batch_id, dict.fromkeys(batch.op_ids, outcome), now)

    assert engine.counts()["succeeded"] == 2 * n
    # One decision each: no gate was looked at again when another qubit ended.
    assert len(engine.events.of_kind("gate")) == n


def test_an_unfinished_op_says_what_holds_it() -> None:
    builder = PlanBuilder("held")
    step(builder, "amp", "Amp", ["0", "1"])
    step(builder, "refine", "Refine", ["0"])
    step(builder, "echo", "Echo", ["0"])
    step(builder, "last", "Echo", ["1"])
    step(builder, "free", "Free", ["2"])
    status_filter(builder, "good", "echo", "Echo")
    step(builder, "after", "T1", ["0"])
    run = Run(builder.build(SPECS))
    engine = run.engine
    engine.tracker.quarantined.add("drive:1")

    assert run.start() == {"amp:Amp@0", "free:Free@2"}
    assert engine.unfinished_reason("free:Free@2") == "left running when execution stopped"
    assert engine.unfinished_reason("echo:Echo@0") == "waiting for unfinished: amp:Amp@0"
    run.end("free:Free@2")
    run.end("amp:Amp@0")
    run.start()
    run.end("refine:Refine@0")
    engine.store.invalidate(("0", "amp"), by="operator")

    # Nothing is on the hardware and nothing can start: the run is over, but not done.
    assert run.start() == set() and not engine.is_done
    assert engine.unfinished_reason("echo:Echo@0") == (
        "input parameter invalidated: amp@0 (by operator)"
    )
    assert engine.unfinished_reason("after:T1@0") == "filter undecided: good@0"
    assert engine.unfinished_reason("amp:Amp@1") == "resource quarantined: drive:1"
    assert engine.unfinished_reason("last:Echo@1") == (
        "resource quarantined: drive:1; waiting for unfinished: amp:Amp@1"
    )
    assert engine.unfinished_reason("free:Free@2") == ""


def test_an_op_held_by_nothing_it_names_says_how_it_was_left() -> None:
    builder = PlanBuilder("idle")
    step(builder, "free", "Free", ["0"])
    run = Run(builder.build(SPECS))

    assert run.engine.unfinished_reason("free:Free@0") == "left ready when execution stopped"
