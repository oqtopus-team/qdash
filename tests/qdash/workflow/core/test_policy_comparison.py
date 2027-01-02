"""One workflow under every scheduling policy: what each changes, and what none may change.

The plan, the device, the tasks and the backend's ``BatchCapability`` are the same in every
comparison; only the policy differs. A virtual clock drives the real scheduler, so each order,
batch and makespan is exact.
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.core import HardwareProfile, OpOutcome, PlanBuilder, Scheduler, TaskCall
from qdash.workflow.core.plan import TaskSpec
from qdash.workflow.core.policy import PluginPolicy
from qdash.workflow.planning import (
    BarrierPlanInput,
    FilterPlanInput,
    StepPlanInput,
    plan_from_steps,
)
from qdash.workflow.planning.registry import resolve_scheduling_policy

from .fakes import FREQ, REGISTRY, AutoBatchingBackend, MuxScan, ReadsReadout
from .helpers import LastTargetFirst, line_device

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from qdash.workflow.core import Batch, CalibrationPlan, Device
    from qdash.workflow.core.policy import Policy


BUILTIN = ("wavefront", "serial", "mux_first", "round")
EVERY_POLICY = (*BUILTIN, "custom")
every_policy = pytest.mark.parametrize("name", EVERY_POLICY)


def policy_of(name: str) -> Policy:
    return PluginPolicy(LastTargetFirst()) if name == "custom" else resolve_scheduling_policy(name)


@dataclass
class Trace:
    """What a run started and when, and what came of it."""

    engine: Scheduler
    workers: int
    calls: list[tuple[float, float, tuple[str, ...]]] = field(default_factory=list)
    fan_out: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def order(self) -> list[str]:
        """Each hardware call in the order it started, its ops joined by ``+``."""
        return ["+".join(ops) for _, _, ops in self.calls]

    @property
    def makespan(self) -> float:
        return max((end for _, end, _ in self.calls), default=0.0)

    @property
    def peak(self) -> int:
        """The most calls that ran at once."""
        starts = [start for start, _, _ in self.calls]
        return max(sum(s <= at < e for s, e, _ in self.calls) for at in starts)

    @property
    def occupancy(self) -> float:
        """The share of the workers' time spent in a call."""
        busy = sum(end - start for start, end, _ in self.calls)
        return busy / (self.workers * self.makespan)

    def ended(self, targets: Collection[str]) -> float:
        """When the last call on any of ``targets`` ended."""
        return max(e for _, e, ops in self.calls if any(o.split("@")[1] in targets for o in ops))

    def statuses(self) -> dict[str, str]:
        return {op.op_id: self.engine.status(op.op_id) for op in self.engine.ops()}


def drive(
    plan: CalibrationPlan,
    name: str,
    *,
    device: Device,
    workers: int = 1,
    max_batch_size: int = 1,
    setup: float = 0.0,
    duration: Callable[[str], float] = lambda _op_id: 1.0,
    failed: Collection[str] = (),
    outputs: Mapping[str, float] | None = None,
    cancel_first: bool = False,
) -> Trace:
    """Run ``plan`` under the policy ``name`` on ``workers`` workers. A call costs ``setup``,
    then lasts as long as its longest op. ``cancel_first`` withdraws the first call once."""
    engine = Scheduler(device, HardwareProfile("p", max_batch_size=max_batch_size))
    for qid in device.adjacency:
        engine.store.commit((qid, FREQ), 5.0, at=0.0)
    engine.submit(plan.ops, gates=plan.gates)
    policy, trace = policy_of(name), Trace(engine, workers)
    running: list[tuple[float, int, Batch]] = []
    ticket = itertools.count()
    now, started = 0.0, set[str]()
    while True:
        free = workers - len(running)
        for batch in engine.dispatch(policy, now, max_batches=free) if free else ():
            if cancel_first:
                cancel_first = False
                engine.cancel(batch.batch_id, now)
                continue
            # Nothing starts before what it waits for ended, nor twice.
            for op in batch.every_op:
                assert op.op_id not in started
                done = (engine.status(before) for before in plan.dependencies[op.op_id])
                assert {"ready", "pending", "running"}.isdisjoint(done), op.op_id
            started.update(op.op_id for op in batch.every_op)
            assert len(batch.ops) <= max_batch_size
            trace.fan_out.update(batch.fan_out)
            end = now + setup + max(duration(op_id) for op_id in batch.op_ids)
            trace.calls.append((now, end, batch.op_ids))
            heapq.heappush(running, (end, next(ticket), batch))
        if not running:
            if engine.is_done:
                return trace
            continue
        now, _, batch = heapq.heappop(running)
        outcomes = {
            op.op_id: OpOutcome("failed", error="no signal")
            if op.op_id in failed
            else OpOutcome(
                "succeeded",
                published=dict.fromkeys(op.writes, 5.0),
                outputs={FREQ: (outputs or {}).get(op.op_id, 5.0)},
            )
            for op in batch.every_op
        }
        engine.complete_batch(batch.batch_id, outcomes, now)


# --- The same calibration under every policy ------------------------------------------------

QUBITS = ("0", "1", "2", "3")
REPRESENTATIVES = {"0": "0", "1": "0", "2": "2", "3": "2"}
TASKS = {**REGISTRY, "MuxScan": MuxScan, "ReadsReadout": ReadsReadout}
MUXES = line_device(4, mux_size=2)
"""Two MUXes of two qubits; the qubits of one share its readout, so their calls exclude each
other unless they are one call."""


def calibration(*after_bring_up: FilterPlanInput | BarrierPlanInput) -> CalibrationPlan:
    """A scan per MUX, a frequency per qubit, then an amplitude many qubits may share."""
    calls = (TaskCall("MuxScan"), TaskCall("ReadsReadout"))
    return plan_from_steps(
        [
            StepPlanInput("bringup", QUBITS, calls, representatives=REPRESENTATIVES),
            *after_bring_up,
            StepPlanInput("amp", QUBITS, (TaskCall("CheckAmplitude"),)),
        ],
        TASKS,
        backend=AutoBatchingBackend(),
    )


SHORT = {"MuxScan": "scan", "ReadsReadout": "freq", "CheckAmplitude": "amp"}


def short(trace: Trace) -> list[str]:
    """``trace.order`` with each call as its task and the targets it ran on."""
    found = []
    for _, _, ops in trace.calls:
        task = ops[0].split(":")[1].split("@")[0]
        found.append(f"{SHORT[task]} {'+'.join(op.split('@')[1] for op in ops)}")
    return found


@pytest.mark.parametrize(
    ("name", "order", "makespan"),
    [
        ("wavefront", "scan 0+2, freq 0, freq 1, freq 2, freq 3, amp 0+1+2+3", 6),
        (
            "serial",
            "scan 0, freq 0, freq 1, scan 2, freq 2, freq 3, amp 0, amp 1, amp 2, amp 3",
            10,
        ),
        (
            "mux_first",
            "scan 0+2, freq 0, amp 0, freq 1, amp 1, freq 2, amp 2, freq 3, amp 3",
            9,
        ),
        ("round", "scan 0+2, freq 0, freq 1, freq 2, freq 3, amp 0+1+2+3", 6),
        (
            "custom",
            "scan 2, freq 3, amp 3, freq 2, amp 2, scan 0, freq 1, amp 1, freq 0, amp 0",
            10,
        ),
    ],
)
def test_one_worker_shows_the_order_each_policy_gives(
    name: str, order: str, makespan: float
) -> None:
    trace = drive(calibration(), name, device=MUXES, max_batch_size=4)

    assert ", ".join(short(trace)) == order
    assert (trace.makespan, trace.peak, trace.occupancy) == (makespan, 1, 1.0)


@pytest.mark.parametrize(
    ("name", "calls", "makespan", "peak", "occupancy"),
    [
        # Each MUX shares its own amplitude call as soon as its qubits are ready.
        ("wavefront", 7, 4, 2, 0.875),
        # One op at a time leaves the second worker idle.
        ("serial", 10, 10, 1, 0.5),
        # Both MUXES are drained at once, each amplitude in a call of its own.
        ("mux_first", 9, 5, 2, 0.9),
        # Every qubit meets for the amplitude: the fewest calls.
        ("round", 6, 4, 2, 0.75),
        ("custom", 10, 5, 2, 1.0),
    ],
)
def test_two_workers_show_how_much_each_policy_shares_and_overlaps(
    name: str, calls: int, makespan: float, peak: int, occupancy: float
) -> None:
    trace = drive(calibration(), name, device=MUXES, workers=2, max_batch_size=4)

    assert (len(trace.calls), trace.makespan, trace.peak) == (calls, makespan, peak)
    assert trace.occupancy == pytest.approx(occupancy)


@every_policy
@pytest.mark.parametrize("workers", [1, 2, 4])
def test_no_policy_breaks_a_dependency_or_a_claim(name: str, workers: int) -> None:
    """:func:`drive` checks the dependencies and the batch size of every call it starts."""
    trace = drive(calibration(), name, device=MUXES, workers=workers, max_batch_size=4)

    assert set(trace.statuses().values()) == {"succeeded"}
    assert trace.peak <= workers
    # One readout per MUX: no two calls that run at once touch the same MUX.
    for (start, end, ops), (other, until, others) in itertools.combinations(trace.calls, 2):
        if start < until and other < end:
            used = [{int(op.split("@")[1]) // 2 for op in each} for each in (ops, others)]
            assert used[0].isdisjoint(used[1]), (ops, others)
    # The scan of each MUX ran once, on its representative, for the other qubit too.
    assert trace.fan_out == {"0": ("1",), "2": ("3",)}
    scans = [op for _, _, ops in trace.calls for op in ops if "MuxScan" in op]
    assert sorted(scans) == ["bringup:MuxScan@0", "bringup:MuxScan@2"]


# --- When each policy pays ------------------------------------------------------------------


def chain(*, by_step: bool = False) -> CalibrationPlan:
    """Four qubits: a call of their own each, then three that any number of them may share.
    ``by_step`` makes each call a step, so plan order goes call by call, not qubit by qubit."""
    names = ("Own", "Shared0", "Shared1", "Shared2")
    specs = [
        TaskSpec(
            name,
            reads=() if index == 0 else (f"p{index - 1}",),
            writes=(f"p{index}",),
            max_batch_size=1 if index == 0 else 16,
        )
        for index, name in enumerate(names)
    ]
    builder = PlanBuilder("chain")
    if by_step:
        for name in names:
            builder.add_sites(name, QUBITS, [TaskCall(name)])
    else:
        builder.add_sites("s", QUBITS, [TaskCall(name) for name in names])
    return builder.build(specs)


APART = line_device(4, mux_size=1)
"""Four qubits that share nothing, so only the workers limit what runs at once."""


def uneven(op_id: str) -> float:
    """The qubits' own calls last 1, 2, 3 and 8; every shared one lasts 1."""
    return (1.0, 2.0, 3.0, 8.0)[int(op_id.split("@")[1])] if ":Own@" in op_id else 1.0


def test_rounds_win_when_calls_are_costly_to_set_up_and_targets_drift_apart() -> None:
    wavefront, rounds = (
        drive(
            chain(), name, device=APART, workers=2, max_batch_size=16, setup=10.0, duration=uneven
        )
        for name in ("wavefront", "round")
    )

    # Going on as soon as it can, no qubit ever meets another; waiting, all four share.
    assert (len(wavefront.calls), wavefront.makespan) == (16, 96.0)
    assert (len(rounds.calls), rounds.makespan) == (7, 63.0)


def test_the_wavefront_wins_when_a_different_target_is_slow_in_every_round() -> None:
    def duration(op_id: str) -> float:
        call, target = op_id.split(":")[1].split("@")
        return 8.0 if target == str(("Own", "Shared0", "Shared1", "Shared2").index(call)) else 1.0

    wavefront, rounds = (
        drive(chain(), name, device=APART, workers=4, duration=duration)
        for name in ("wavefront", "round")
    )

    # Each round lasts as long as its slowest target, and each qubit is slow in only one.
    assert (wavefront.makespan, rounds.makespan) == (11.0, 32.0)
    assert wavefront.occupancy == 1.0 and rounds.occupancy < 0.5


def test_draining_muxes_gives_the_first_results_early_when_workers_are_scarce() -> None:
    wavefront, drained = (
        drive(chain(by_step=True), name, device=APART, workers=2)
        for name in ("wavefront", "mux_first")
    )

    # As much work in the same time, but half of the qubits are done halfway through it.
    assert wavefront.makespan == drained.makespan == 8.0
    assert [wavefront.ended({qid}) for qid in QUBITS] == [7.0, 7.0, 8.0, 8.0]
    assert [drained.ended({qid}) for qid in QUBITS] == [4.0, 4.0, 8.0, 8.0]


def test_the_wavefront_wins_over_draining_muxes_when_calls_can_be_shared() -> None:
    wavefront, drained = (
        drive(
            chain(by_step=True),
            name,
            device=APART,
            workers=2,
            max_batch_size=16,
            setup=10.0,
            duration=uneven,
        )
        for name in ("wavefront", "mux_first")
    )

    assert (len(wavefront.calls), wavefront.makespan) == (10, 63.0)
    assert (len(drained.calls), drained.makespan) == (16, 96.0)


def test_one_op_at_a_time_is_the_slowest_and_the_only_order_that_never_overlaps() -> None:
    traces = {
        name: drive(chain(), name, device=APART, workers=4, max_batch_size=16) for name in BUILTIN
    }

    assert {name for name, trace in traces.items() if trace.peak == 1} == {"serial"}
    assert max(traces, key=lambda name: traces[name].makespan) == "serial"


# --- What no policy changes -----------------------------------------------------------------

PASSED = FilterPlanInput("passed", "status", "bringup", ("MuxScan", "ReadsReadout"))
HIGH = FilterPlanInput(
    "high",
    "metric",
    "bringup",
    ("MuxScan", "ReadsReadout"),
    call_id="ReadsReadout",
    metric=FREQ,
    threshold=5.0,
)


def outcome(trace: Trace) -> tuple[Any, ...]:
    engine = trace.engine
    decisions = {
        gate_id: (found.state, found.reason) for gate_id, found in engine.gate_decisions().items()
    }
    values = {key: engine.store.value(key) for key in engine.store.values()}
    return trace.statuses(), decisions, values


@every_policy
@pytest.mark.parametrize("between", [(), (BarrierPlanInput("wait"),)], ids=["filter", "barrier"])
def test_filters_barriers_and_failures_end_alike_under_every_policy(
    name: str, between: tuple[BarrierPlanInput, ...]
) -> None:
    """The fit of qubit 1's share of the scan fails, and qubit 2's frequency is too low."""
    plan = calibration(*between, PASSED, HIGH)

    def run(policy: str) -> Trace:
        return drive(
            plan,
            policy,
            device=MUXES,
            workers=2,
            max_batch_size=4,
            failed={"bringup:MuxScan@1"},
            outputs={"bringup:ReadsReadout@2": 4.0},
        )

    trace = run(name)

    assert outcome(trace) == outcome(run("wavefront"))
    statuses = trace.statuses()
    ended = {op_id: status for op_id, status in statuses.items() if status != "succeeded"}
    assert ended == {
        "bringup:MuxScan@1": "failed",
        "bringup:ReadsReadout@1": "skipped",
        "amp:CheckAmplitude@1": "skipped",
        "amp:CheckAmplitude@2": "skipped",
    }
    if between:
        first = min(start for start, _, ops in trace.calls if ops[0].startswith("amp:"))
        assert first >= max(end for _, end, ops in trace.calls if ops[0].startswith("bringup:"))


@every_policy
def test_a_withdrawn_call_runs_again_under_every_policy(name: str) -> None:
    again = drive(calibration(), name, device=MUXES, max_batch_size=4, cancel_first=True)
    plain = drive(calibration(), name, device=MUXES, max_batch_size=4)

    assert outcome(again) == outcome(plain)
    assert sorted(op for call in again.calls for op in call[2]) == sorted(
        op for call in plain.calls for op in call[2]
    )


def test_every_built_in_policy_orders_something_its_own_way() -> None:
    """No two names for one behavior: some workload tells every two of them apart."""

    def orders(name: str) -> tuple[list[str], ...]:
        return (
            drive(calibration(), name, device=MUXES, workers=2, max_batch_size=4).order,
            drive(chain(), name, device=APART, workers=2, max_batch_size=16).order,
        )

    seen = {name: orders(name) for name in BUILTIN}
    for one, other in itertools.combinations(BUILTIN, 2):
        assert seen[one] != seen[other], (one, other)
