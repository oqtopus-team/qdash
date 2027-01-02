"""What a filter, and a barrier before or after it, cost or save, on the real scheduler.

Run ``uv run python -m tests.qdash.workflow.core._filter_bench`` from the repository root.
Every workload runs the same measurements in five arrangements:

- ``no-filter``: TaskA, TaskB
- ``incremental``: TaskA, Filter, TaskB
- ``barrier-before``: TaskA, Barrier, Filter, TaskB
- ``barrier-after``: TaskA, Filter, Barrier, TaskB
- ``planning``: TaskA, Filter, then TaskB in a plan of its own, made from the qubits that
  passed, as a two-qubit step with a planner gets one

Time is virtual and synthetic, so makespans compare arrangements and predict no device: a batch
takes a fixed setup, a little per target, and its slowest op, whose length a seeded factor per
qubit sets. Only ``sched_ms``, ``gate_us`` and ``peak_MiB`` are measured on this computer. A
chip serves one mode at a time, as ``ExecutionSession`` drives it: the session is set up again
when the mode changes, and for a new plan. The synthetic planner takes every coupling whose
qubits passed, without ordering groups, so ``planning`` shows the cost of the boundary alone.

Each run is checked: every arrangement must pass the same qubits, and measure the same values
on them as ``no-filter`` did.
"""

from __future__ import annotations

import argparse
import heapq
import math
import sys
import time
import tracemalloc
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

import numpy as np
from typing_extensions import override

from qdash.workflow.core import (
    BatchPolicy,
    Device,
    HardwareProfile,
    PlanBuilder,
    Scheduler,
    TaskCall,
    TaskSpec,
)
from qdash.workflow.core.operation import TargetId
from qdash.workflow.core.resources import Claim, ResourceSpec
from qdash.workflow.core.scheduler import OpOutcome

from ._sim import synthetic_device

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.workflow.core import CalibrationPlan
    from qdash.workflow.core.operation import Batch
    from qdash.workflow.core.scheduler import _GateState

Arrangement = Literal["no-filter", "incremental", "barrier-before", "barrier-after", "planning"]
ARRANGEMENTS: tuple[Arrangement, ...] = (
    "no-filter",
    "incremental",
    "barrier-before",
    "barrier-after",
    "planning",
)

THRESHOLD = 20.0
SETUP_S = 1.0
"""Seconds every hardware call takes, however few targets it measures."""
PER_TARGET_S = 0.05
SESSION_S = 5.0
"""Seconds to set the backend session up again."""
ACQUIRE_S = {"TaskA": 4.0, "TaskB": 6.0, "TaskB2Q": 6.0}

SPECS = (
    TaskSpec("TaskA", writes=("metric",)),
    TaskSpec("TaskB", reads=("metric",), writes=("result",)),
    TaskSpec("TaskB2Q", reads=("control.metric", "target.metric"), writes=("zx",), mode="2q"),
)


@dataclass(frozen=True)
class Workload:
    """One chip and how its qubits differ. ``batch`` targets may share a hardware call."""

    name: str
    qubits: int = 64
    batch: int = 1
    workers: int = 4
    excluded: float = 0.25
    """The share of the qubits whose metric is below the threshold."""
    spread: float = 0.0
    """How far a qubit's durations may lie from 1, drawn evenly: 0.5 is 0.5 to 1.5."""
    outlier: float = 1.0
    """The factor of one slow qubit."""
    contended: bool = False
    """Four qubits share one readout line, which serves one call at a time."""
    two_qubit: bool = False
    """TaskB runs on couplings, in a mode of its own."""
    calls: int = 1
    """How many calls TaskB's step makes on each target, one after another."""
    setup_s: float = SETUP_S
    seed: int = 7

    def device(self) -> Device:
        if self.contended:
            return synthetic_device(self.qubits)
        lines = {str(i): f"line:{i}" for i in range(self.qubits)}
        return Device(
            self.name,
            {line: ResourceSpec(line) for line in lines.values()},
            {
                (qid, role): frozenset({Claim(line)})
                for qid, line in lines.items()
                for role in ("drive", "readout")
            },
        )

    def metrics(self) -> dict[str, float]:
        """TaskA's measured value per qubit; exactly ``excluded`` of them are too low."""
        rng = np.random.default_rng(self.seed)
        low = set(rng.permutation(self.qubits)[: round(self.qubits * self.excluded)].tolist())
        return {str(i): THRESHOLD + (-5.0 if i in low else 5.0) for i in range(self.qubits)}

    def factors(self) -> dict[str, float]:
        """How long each qubit's measurements take, as a multiple of the usual length."""
        rng = np.random.default_rng(self.seed + 1)
        drawn = 1.0 + self.spread * rng.uniform(-1.0, 1.0, self.qubits)
        if self.outlier != 1.0:
            drawn[rng.integers(self.qubits)] = self.outlier
        return {str(i): float(factor) for i, factor in enumerate(drawn)}

    def sites(self) -> tuple[str, ...]:
        """Where TaskB would run if no filter left anything out."""
        if self.two_qubit:
            return tuple(f"{i}-{i + 1}" for i in range(0, self.qubits - 1, 2))
        return tuple(str(i) for i in range(self.qubits))


WORKLOADS = (
    Workload("uniform", qubits=256),
    Workload("heterogeneous", qubits=256, spread=0.5),
    Workload("slow-outlier", workers=8, outlier=8.0),
    Workload("excluded-0%", batch=16, workers=8, excluded=0.0, spread=0.5),
    Workload("excluded-25%", batch=16, workers=8, excluded=0.25, spread=0.5),
    Workload("excluded-50%", batch=16, workers=8, excluded=0.5, spread=0.5),
    Workload("excluded-75%", batch=16, workers=8, excluded=0.75, spread=0.5),
    Workload("costly-setup", batch=16, excluded=0.5, spread=0.1, calls=3, setup_s=10.0),
    # The best and worst kind of case --sweep finds for the incremental filter.
    Workload(
        "long-tail",
        qubits=128,
        batch=8,
        workers=16,
        excluded=0.75,
        spread=0.5,
        outlier=10.0,
        calls=2,
        setup_s=10.0,
        seed=744,
    ),
    Workload(
        "shrunk-batches",
        qubits=96,
        batch=32,
        workers=16,
        excluded=0.5,
        spread=0.5,
        outlier=10.0,
        calls=4,
        seed=4,
    ),
    Workload("contended", workers=32, spread=0.5, contended=True),
    Workload("1q-to-2q", batch=8, spread=0.5, two_qubit=True),
    Workload("scale-64", qubits=64, batch=16, spread=0.5),
    Workload("scale-256", qubits=256, batch=16, spread=0.5),
    Workload("scale-1000", qubits=1000, batch=16, spread=0.5),
)


@dataclass
class BenchResult:
    """What one arrangement of one workload took, and what it decided and measured."""

    workload: str
    arrangement: Arrangement
    makespan_s: float = 0.0
    busy_s: float = 0.0
    idle_s: float = 0.0
    dispatched_ops: int = 0
    excluded_ops: int = 0
    batches: int = 0
    sessions_recreated: int = 0
    gates: int = 0
    scheduler_ms: float = 0.0
    gate_us: float = 0.0
    peak_mib: float = 0.0
    passed: frozenset[str] = frozenset()
    values: dict[str, float] = field(default_factory=dict, repr=False)
    """TaskB's result per site."""
    ended: dict[str, float] = field(default_factory=dict, repr=False)
    """When TaskB last ended, per site."""

    @property
    def mean_end_s(self) -> float:
        """When a target TaskB ran on was finished, on average; NaN if it ran on none."""
        return sum(self.ended.values()) / len(self.ended) if self.ended else math.nan

    @property
    def utilization(self) -> float:
        total = self.busy_s + self.idle_s
        return self.busy_s / total if total else math.nan

    @property
    def mean_batch(self) -> float:
        return self.dispatched_ops / self.batches if self.batches else math.nan


class _TimedScheduler(Scheduler):
    """Times the gates it decides, whose cost is part of ``complete_batch``."""

    gate_ns = 0

    @override
    def _decide(self, state: _GateState, now: float) -> None:
        started = time.perf_counter_ns()
        super()._decide(state, now)
        self.gate_ns += time.perf_counter_ns() - started


class _Clock:
    """Runs plans one after another on the workload's virtual chip."""

    def __init__(self, workload: Workload, result: BenchResult) -> None:
        self.workload, self.result = workload, result
        self.device = workload.device()
        self.profile = HardwareProfile("bench", max_batch_size=workload.batch)
        self.metrics, self.factors = workload.metrics(), workload.factors()
        self.now = 0.0
        self.mode = "default"

    def _renew_session(self, mode: str) -> None:
        self.now += SESSION_S
        self.mode = mode
        self.result.sessions_recreated += 1

    def _duration(self, batch: Batch) -> float:
        slowest = max(
            ACQUIRE_S[op.task_name] * max(self.factors[q] for q in op.qubits) for op in batch.ops
        )
        targets = sum(len(op.qubits) for op in batch.ops)
        return self.workload.setup_s + PER_TARGET_S * targets + slowest

    def _outcome(self, task_name: str, site: str) -> dict[str, float]:
        measured = [self.metrics[q] for q in TargetId(site).qubits]
        if task_name == "TaskA":
            return {"metric": measured[0]}
        value = sum(measured) + int(TargetId(site).qubits[0]) / 1000
        self.result.values[site] = value
        self.result.ended[site] = self.now
        return {"result": value}

    def run(self, plan: CalibrationPlan, *, new_session: bool = False) -> _TimedScheduler:
        """Run ``plan`` from now on, as the driver loop of ``ExecutionSession`` does."""
        result, workers = self.result, self.workload.workers
        engine = _TimedScheduler(self.device, self.profile, serial_modes=True, max_events=10_000)
        policy = BatchPolicy()
        if new_session and plan.ops:
            self._renew_session(plan.ops[0].mode)
        spent = time.thread_time_ns()
        engine.submit(plan.ops, self.now, gates=plan.gates)
        spent = time.thread_time_ns() - spent
        running: list[tuple[float, int, Batch]] = []
        while not engine.is_done:
            started = time.thread_time_ns()
            admitted = engine.dispatch(policy, self.now, max_batches=workers - len(running))
            spent += time.thread_time_ns() - started
            for batch in admitted:
                if batch.mode != self.mode:
                    self._renew_session(batch.mode)
                duration = self._duration(batch)
                result.batches += 1
                result.dispatched_ops += len(batch.ops)
                result.busy_s += duration
                heapq.heappush(running, (self.now + duration, result.batches, batch))
            if not running:
                raise RuntimeError(f"{result.workload}: nothing can start: {engine.counts()}")
            self.now = running[0][0]
            while running and running[0][0] == self.now:
                _, _, batch = heapq.heappop(running)
                outcomes = {}
                for op in batch.ops:
                    outputs = self._outcome(op.task_name, op.sites[0])
                    (value,) = outputs.values()
                    outcomes[op.op_id] = OpOutcome(
                        "succeeded", published=dict.fromkeys(op.writes, value), outputs=outputs
                    )
                started = time.thread_time_ns()
                engine.complete_batch(batch.batch_id, outcomes, self.now)
                spent += time.thread_time_ns() - started
        result.scheduler_ms += spent / 1e6
        result.gate_us += engine.gate_ns / 1e3
        result.gates += len(plan.gates)
        result.excluded_ops += len(engine.excluded_ops)
        return engine


def _with_filter(builder: PlanBuilder) -> PlanBuilder:
    return builder.add_filter(
        "filter",
        kind="metric",
        source_step="a",
        source_calls=["TaskA"],
        call_id="TaskA",
        metric="metric",
        threshold=THRESHOLD,
    )


def _run_once(workload: Workload, arrangement: Arrangement) -> BenchResult:
    result = BenchResult(workload.name, arrangement)
    clock = _Clock(workload, result)
    name = "TaskB2Q" if workload.two_qubit else "TaskB"
    task_b = [TaskCall(name, call_id=f"{name}-{i}") for i in range(workload.calls)]
    builder = PlanBuilder("bench").add_1q("a", range(workload.qubits), [TaskCall("TaskA")])
    if arrangement == "barrier-before":
        builder.barrier(on_failure="continue")
    if arrangement != "no-filter":
        _with_filter(builder)
    if arrangement == "barrier-after":
        builder.barrier(on_failure="continue")
    if arrangement != "planning":
        builder.add_sites("b", workload.sites(), task_b)
    engine = clock.run(builder.build(SPECS))
    if arrangement == "no-filter":
        result.passed = frozenset(q for q, v in clock.metrics.items() if v >= THRESHOLD)
    else:
        decisions = engine.gate_decisions().values()
        result.passed = frozenset(d.target for d in decisions if d.state == "eligible")
    if arrangement == "planning":
        sites = workload.sites()
        chosen = [s for s in sites if result.passed.issuperset(TargetId(s).qubits)]
        result.excluded_ops = (len(sites) - len(chosen)) * workload.calls
        clock.run(PlanBuilder("late").add_sites("b", chosen, task_b).build(SPECS), new_session=True)
    result.makespan_s = clock.now
    result.idle_s = max(workload.workers * clock.now - result.busy_s, 0.0)
    return result


def run(workload: Workload, arrangement: Arrangement, *, repeats: int = 3) -> BenchResult:
    """Run one arrangement ``repeats`` times for its least CPU time, then once more under
    ``tracemalloc``, which slows it, for its peak memory."""
    runs = [_run_once(workload, arrangement) for _ in range(repeats)]
    best = min(runs, key=lambda result: result.scheduler_ms)
    tracemalloc.start()
    try:
        _run_once(workload, arrangement)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return replace(best, peak_mib=peak / 2**20)


def check_parity(workload: Workload, results: Mapping[Arrangement, BenchResult]) -> None:
    """Refuse arrangements that pass other qubits or measure other values than ``no-filter``."""
    reference = results["no-filter"]
    expected = {
        site: value
        for site, value in reference.values.items()
        if reference.passed.issuperset(TargetId(site).qubits)
    }
    for arrangement, result in results.items():
        if result.passed != reference.passed:
            raise RuntimeError(f"{workload.name}: {arrangement} passed other qubits")
        if arrangement != "no-filter" and result.values != expected:
            raise RuntimeError(f"{workload.name}: {arrangement} measured other values")


def compare(workload: Workload, *, repeats: int = 3) -> dict[Arrangement, BenchResult]:
    """Every arrangement of ``workload``, checked against each other."""
    results = {a: run(workload, a, repeats=repeats) for a in ARRANGEMENTS}
    check_parity(workload, results)
    return results


_HEADER = (
    "| workload | arrangement | makespan_s | vs incremental | mean_end_s | util% | idle_worker_s | ops "
    "| excluded | batches | mean_batch | sessions | sched_ms | gate_us | peak_MiB |\n"
    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: "
    "| ---: |\n"
)


def _row(result: BenchResult, incremental: BenchResult) -> str:
    change = (result.makespan_s / incremental.makespan_s - 1) * 100
    cells = (
        result.workload, result.arrangement, f"{result.makespan_s:.1f}", f"{change:+.1f}%",
        f"{result.mean_end_s:.1f}",
        f"{result.utilization * 100:.1f}", f"{result.idle_s:.1f}", result.dispatched_ops,
        result.excluded_ops, result.batches, f"{result.mean_batch:.1f}",
        result.sessions_recreated, f"{result.scheduler_ms:.2f}", f"{result.gate_us:.0f}",
        f"{result.peak_mib:.2f}",
    )  # fmt: skip
    return f"| {' | '.join(map(str, cells))} |\n"


def random_workload(seed: int) -> Workload:
    rng = np.random.default_rng(seed)

    def pick(*choices: float) -> float:
        return choices[rng.integers(len(choices))]

    return Workload(
        f"random-{seed}",
        qubits=int(pick(32, 48, 64, 96, 128)),
        batch=int(pick(1, 4, 8, 16, 32)),
        workers=int(pick(1, 2, 4, 8, 16)),
        excluded=pick(0.0, 0.25, 0.5, 0.75),
        spread=pick(0.0, 0.1, 0.5),
        outlier=pick(1.0, 10.0),
        calls=int(pick(1, 2, 4)),
        setup_s=pick(1.0, 10.0, 30.0),
        seed=seed,
    )


def _sweep(count: int) -> str:
    """The makespan of the incremental filter against that of a barrier before the filter, on
    the first ``count`` random workloads."""
    changes: dict[str, list[float]] = {"one target per call": [], "up to 32 per call": []}
    for seed in range(count):
        workload = random_workload(seed)
        incremental = _run_once(workload, "incremental").makespan_s
        change = incremental / _run_once(workload, "barrier-before").makespan_s - 1
        kind = "one target per call" if workload.batch == 1 else "up to 32 per call"
        changes[kind].append(change * 100)
    lines = []
    for kind, values in changes.items():
        if not values:
            lines.append(f"{kind}: 0 workloads\n")
            continue
        values.sort()
        faster = sum(value < -0.1 for value in values)
        slower = sum(value > 0.1 for value in values)
        lines.append(
            f"{kind}: {len(values)} workloads, {faster} faster, "
            f"{len(values) - faster - slower} within 0.1%, {slower} slower; "
            f"best {values[0]:+.1f}%, median {values[len(values) // 2]:+.1f}%, "
            f"worst {values[-1]:+.1f}%\n"
        )
    return "".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    names = [workload.name for workload in WORKLOADS]
    parser.add_argument("--workloads", nargs="+", choices=names, default=names)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--sweep",
        type=int,
        metavar="N",
        help="instead, compare incremental with barrier-before on N random workloads",
    )
    args = parser.parse_args(argv)
    if args.sweep is not None:
        sys.stdout.write(_sweep(args.sweep))
        return 0
    sys.stdout.write(_HEADER)
    for workload in WORKLOADS:
        if workload.name not in args.workloads:
            continue
        results = compare(workload, repeats=args.repeats)
        for result in results.values():
            sys.stdout.write(_row(result, results["incremental"]))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
