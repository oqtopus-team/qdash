"""Scheduler CPU of a 1024-qubit, 3,072-op run, as the V2 driver loop drives the engine.

Run ``uv run python -m tests.qdash.workflow.core._dispatch_bench`` from the repository root.
Each scenario submits a three-call chain on every qubit and runs it as
``ExecutionSession`` does: dispatch into free workers (``max_batches``), then complete
the earliest batch, with no hardware. It reports the thread CPU spent in
``Scheduler.dispatch`` and ``Scheduler.complete_batch``, and that time as a share of a run of
``--elapsed`` seconds (78.697 s: the 1024-qubit run the target was set against).

Scenarios: ``mapped`` (QuEL-like wiring, one op per call), ``contended`` (no wiring:
every op claims the whole chip, so all but one ready op is blocked), ``native`` and
``contended-native`` (the same under a backend that batches four targets per call, for a
step that does not ask for batching), and ``batched`` (a ``batch=True`` step: every op may
share calls of up to four), and ``qa`` (the QA run: that profile on 256 MUXes of 4 qubits,
calls of 80 ms, 240 ms on MUX 0). Each also reports how often the ready ops were built into a tuple and how many ready ops
were read lazily, the scans dispatch makes.
"""

from __future__ import annotations

import argparse
import heapq
import sys
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.workflow.core import (
    BatchPolicy,
    Device,
    HardwareProfile,
    PlanBuilder,
    Scheduler,
    TaskCall,
)
from qdash.workflow.core.scheduler import OpOutcome

from ._sim import device_qubits, sim_task_specs, synthetic_device

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from qdash.workflow.core import TaskRun
    from qdash.workflow.core.operation import Batch

SCENARIOS = ("mapped", "contended", "native", "contended-native", "batched", "qa")


@dataclass(frozen=True)
class BenchResult:
    scenario: str
    ops: int
    batches: int
    dispatches: int
    dispatch_ms: float
    complete_ms: float
    tuple_builds: int = 0
    lazy_reads: int = 0

    @property
    def scheduler_ms(self) -> float:
        return self.dispatch_ms + self.complete_ms


def _workload(scenario: str, n: int) -> tuple[Device, HardwareProfile, tuple[TaskRun, ...]]:
    device = synthetic_device(n)
    ops = (
        PlanBuilder("bench")
        .add_1q(
            "chain",
            device_qubits(device),
            [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse"), TaskCall("CheckRamsey")],
        )
        .build(sim_task_specs(None))
        .ops
    )
    profile: HardwareProfile = HardwareProfile("conservative")
    if scenario in ("native", "contended-native", "batched", "qa"):
        profile = HardwareProfile("batching", max_batch_size=4)
        # A step that leaves batching unset on a backend that batches nothing unasked.
        ops = tuple(replace(op, fusable=False) for op in ops)
    if scenario.startswith("contended"):
        device = Device("unmapped", {}, {}, device.adjacency)
    if scenario == "batched":
        ops = tuple(
            replace(op, fusable=True, batch_hint="batch:chain", max_batch_size=4) for op in ops
        )
    return device, profile, ops


class _ProbedEngine(Scheduler):
    """Counts the ready tuples built and the ready ops read lazily."""

    tuple_builds = 0
    lazy_reads = 0

    @override
    def ready_ops(self) -> tuple[TaskRun, ...]:
        if self._ready_ops is None:
            self.tuple_builds += 1
        return super().ready_ops()

    @override
    def iter_ready(self) -> Iterator[TaskRun]:
        for op in super().iter_ready():
            self.lazy_reads += 1
            yield op


def _duration(scenario: str, batch: Batch) -> float:
    if scenario != "qa":
        return 0.0256
    slow = any(int(op.sites[0]) < 4 for op in batch.ops)
    return 0.240 if slow else 0.080


def run(scenario: str, n: int = 1024, workers: int = 4) -> BenchResult:
    """Run ``scenario`` on ``n`` qubits with ``workers`` batches at once."""
    device, profile, ops = _workload(scenario, n)
    engine = _ProbedEngine(device, profile, serial_modes=True, max_events=10_000)
    engine.submit(ops, 0.0)
    policy = BatchPolicy()
    heap: list[tuple[float, int, Batch]] = []
    now, seq, dispatches, batches = 0.0, 0, 0, 0
    dispatch_s = complete_s = 0.0
    while not engine.is_done:
        free = workers - len(heap)
        if free > 0:
            start = time.thread_time()
            admitted = engine.dispatch(policy, now, max_batches=free)
            dispatch_s += time.thread_time() - start
            dispatches += 1
            for batch in admitted:
                seq += 1
                heapq.heappush(heap, (now + _duration(scenario, batch), seq, batch))
            batches += len(admitted)
            if admitted and len(heap) < workers:
                continue
        if not heap:
            break
        now, _, batch = heapq.heappop(heap)
        outcomes = {
            op.op_id: OpOutcome("succeeded", published=dict.fromkeys(op.writes, 1.0))
            for op in batch.ops
        }
        start = time.thread_time()
        engine.complete_batch(batch.batch_id, outcomes, now)
        complete_s += time.thread_time() - start
    if engine.counts() != {"succeeded": len(ops)}:
        raise RuntimeError(f"{scenario}: not every op succeeded: {engine.counts()}")
    return BenchResult(
        scenario,
        len(ops),
        batches,
        dispatches,
        dispatch_s * 1e3,
        complete_s * 1e3,
        engine.tuple_builds,
        engine.lazy_reads,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qubits", type=int, default=1024)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--elapsed", type=float, default=78.697)
    parser.add_argument("--scenarios", nargs="+", default=list(SCENARIOS), choices=SCENARIOS)
    args = parser.parse_args(argv)
    out = sys.stdout
    out.write(
        "scenario          ops  batches  dispatch_ms  complete_ms  cpu_ms  cpu_pct"
        "  tuples  lazy_reads\n"
    )
    for scenario in args.scenarios:
        result = run(scenario, args.qubits, args.workers)
        share = result.scheduler_ms / (args.elapsed * 1e3) * 100
        out.write(
            f"{scenario:<16} {result.ops:>5} {result.batches:>8} {result.dispatch_ms:>12.1f} "
            f"{result.complete_ms:>12.1f} {result.scheduler_ms:>7.1f} {share:>7.2f}%"
            f" {result.tuple_builds:>7} {result.lazy_reads:>11}\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
