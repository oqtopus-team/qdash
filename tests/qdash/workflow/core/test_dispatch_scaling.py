"""Dispatch skips ready ops a held resource blocks, and starts exactly what it did before.

An op a running batch blocks (an exclusive line it holds, a mode it set) cannot start until
that batch releases it: dispatch parks it on that resource instead of checking it again on
every dispatch, and keeps the ready set ordered as ops come and go instead of sorting it. A
reference engine with both turned off admits the same ops, in the same order, on contended,
mapped, mixed-mode, prioritized and failing workloads; at 1024 qubits the parked engine
checks each op's claims a few times instead of once per op per dispatch.
"""

from __future__ import annotations

import heapq
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.workflow.core import (
    BatchPolicy,
    Device,
    HardwareProfile,
    PlanBuilder,
    Scheduler,
    TaskCall,
)
from qdash.workflow.core.resources import ResourceTracker
from qdash.workflow.core.scheduler import OpOutcome

from ._sim import (
    device_qubits,
    heterogeneous_workload,
    quel3_profile,
    sim_task_specs,
    synthetic_device,
)

if TYPE_CHECKING:
    from qdash.workflow.core import TaskRun
    from qdash.workflow.core.operation import Batch

_NEVER = frozenset({"\x00no mode"})


class Unparked(Scheduler):
    """The engine as it dispatched before: every ready op proposed and checked on every
    dispatch, the ready set sorted each time, and no shortcut on modes or priorities."""

    @override
    def may_start(self, op: TaskRun) -> bool:
        return True

    @override
    def startable_ops(self) -> tuple[TaskRun, ...]:
        return self.ready_ops()

    @override
    def ready_modes(self) -> frozenset[str]:
        return _NEVER

    @override
    def ready_priorities_uniform(self) -> bool:
        return False


def chain(device: Device) -> tuple[TaskRun, ...]:
    return (
        PlanBuilder("chain")
        .add_1q(
            "chain",
            device_qubits(device),
            [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse"), TaskCall("CheckRamsey")],
        )
        .build(sim_task_specs(None))
        .ops
    )


def unmapped(device: Device) -> Device:
    """``device`` without its wiring: every op claims the whole chip and runs alone."""
    return Device("unmapped", {}, {}, device.adjacency)


def run(
    engine: Scheduler,
    ops: tuple[TaskRun, ...],
    *,
    workers: int = 4,
    failing: frozenset[str] = frozenset(),
) -> list[tuple[str, ...]]:
    """Run ``ops`` as the V2 driver does (dispatch into free workers, complete the earliest
    batch); the op IDs of each batch admitted, in order."""
    engine.submit(ops, 0.0)
    policy = BatchPolicy()
    admitted: list[tuple[str, ...]] = []
    heap: list[tuple[float, int, Batch]] = []
    now, seq = 0.0, 0
    while not engine.is_done:
        free = workers - len(heap)
        if free > 0:
            batches = engine.dispatch(policy, now, max_batches=free)
            for batch in batches:
                seq += 1
                duration = 1.0 + (seq % 3) * 0.25
                heapq.heappush(heap, (now + duration, seq, batch))
                admitted.append(batch.op_ids)
            if batches and len(heap) < workers:
                continue
        if not heap:
            break
        now, _, batch = heapq.heappop(heap)
        outcomes = {
            op.op_id: OpOutcome("failed", error="simulated")
            if op.op_id in failing
            else OpOutcome("succeeded", published=dict.fromkeys(op.writes, 1.0))
            for op in batch.ops
        }
        engine.complete_batch(batch.batch_id, outcomes, now)
    return admitted


def both(make: type[Scheduler], device: Device, profile: HardwareProfile) -> Scheduler:
    return make(device, profile, serial_modes=True)


CONSERVATIVE = HardwareProfile("conservative")


@pytest.mark.parametrize(
    "workload",
    [
        "contended",
        "mapped",
        "mixed_modes",
        "mixed_modes_alone",
        "priorities",
        "fused_priorities",
        "failures",
    ],
)
def test_parking_admits_what_the_full_scan_admitted(workload: str) -> None:
    device = synthetic_device(64)
    profile: HardwareProfile = CONSERVATIVE
    ops = chain(device)
    failing: frozenset[str] = frozenset()
    if workload == "contended":
        device = unmapped(device)
    elif workload in ("mixed_modes", "mixed_modes_alone"):
        ops = heterogeneous_workload(device, ttl_s=None).ops
        profile = quel3_profile() if workload == "mixed_modes" else CONSERVATIVE
    elif workload in ("priorities", "fused_priorities"):
        ops = tuple(replace(op, priority=int(op.sites[0]) % 3) for op in ops)
        profile = quel3_profile() if workload == "fused_priorities" else CONSERVATIVE
    elif workload == "failures":
        failing = frozenset(op.op_id for op in ops[::7])

    expected = run(both(Unparked, device, profile), ops, failing=failing)
    found = run(both(Scheduler, device, profile), ops, failing=failing)

    assert found == expected
    assert sum(len(batch) for batch in found) > 0


def test_a_contended_1024_qubit_run_checks_each_op_a_few_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = unmapped(synthetic_device(1024))
    ops = chain(device)
    checks = {"count": 0}
    check = ResourceTracker.check

    def counted(self: ResourceTracker, *args: Any, **kwargs: Any) -> str | None:
        checks["count"] += 1
        return check(self, *args, **kwargs)

    monkeypatch.setattr(ResourceTracker, "check", counted)
    engine = both(Scheduler, device, CONSERVATIVE)

    admitted = run(engine, ops)

    assert len(admitted) == len(ops) == 3072
    assert engine.counts() == {"succeeded": 3072}
    # A full scan checked every ready op on every dispatch: millions of checks.
    assert checks["count"] < 8 * len(ops)


def test_a_parked_op_is_shown_again_once_what_blocked_it_is_released() -> None:
    device = unmapped(synthetic_device(4))
    first, second, *_ = chain(device)[::3]
    engine = both(Scheduler, device, CONSERVATIVE)
    engine.submit((first, second), 0.0)

    [batch] = engine.dispatch(BatchPolicy(), 0.0, max_batches=1)
    assert batch.op_ids == (first.op_id,)
    # Blocked by the chip ``first`` holds: parked, out of what a policy is shown.
    assert not engine.may_start(second)
    assert engine.startable_ops() == () and engine.ready_ops() == (second,)
    assert engine.dispatch(BatchPolicy(), 0.0, max_batches=1) == []

    engine.complete_batch(batch.batch_id, {first.op_id: OpOutcome("succeeded", published={})}, 1.0)

    assert engine.startable_ops() == (second,)
    [again] = engine.dispatch(BatchPolicy(), 1.0, max_batches=1)
    assert again.op_ids == (second.op_id,)


def test_a_1024_qubit_run_reads_ready_ops_lazily_one_at_a_time() -> None:
    """The QA run (the default profile, 256 MUXes of 4 qubits, four workers): dispatch
    reads ready ops only as far as it admits, never rebuilding the ready set per dispatch."""
    from ._dispatch_bench import run as bench

    result = bench("qa")

    assert result.ops == result.batches == 3072
    # Before: one ready tuple per dispatch (3,070) and 2.6 million ready ops read.
    assert result.tuple_builds <= 2
    assert result.lazy_reads < 5 * result.ops
