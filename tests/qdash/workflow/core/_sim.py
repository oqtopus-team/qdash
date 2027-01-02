"""Virtual-clock simulation on the real engine, plus synthetic chips from 64Q to 2048Q.

:class:`Simulator` drives the exact :class:`~qdash.workflow.core.scheduler.Scheduler` and
:class:`~qdash.workflow.core.policy.Policy` a live run uses; only time, durations, faults and
measured values are synthetic. There is no second scheduler to drift out of sync.

Run ``uv run python -m tests.qdash.workflow.core._sim --sizes 64 144 1024`` from the repository
root for a policy comparison table.
"""

from __future__ import annotations

import argparse
import heapq
import itertools
import math
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash.workflow.core.operation import HOST_MEMORY, Batch, Device, ParamKey, TargetId, TaskRun
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.plan import CalibrationPlan, PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.policy import BatchPolicy, Policy, SerialPolicy
from qdash.workflow.core.resources import Claim, ResourceSpec
from qdash.workflow.core.scheduler import OpOutcome, Scheduler

from ._sim_crosstalk import DistanceRule
from ._sim_model import FeasibilityReport, SimProfile, analyze_feasibility
from ._sim_policies import StepPolicy, WavefrontPolicy, estimate_s

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.workflow.core.crosstalk import CrosstalkRule

__all__ = [
    "POLICIES",
    "PROFILES",
    "SimConfig",
    "SimulationMetrics",
    "Simulator",
    "ValueFn",
    "cross_region_couplings",
    "device_couplings",
    "device_qubits",
    "full_chip_profile",
    "heavy_hex_adjacency",
    "heterogeneous_workload",
    "homogeneous_workload",
    "main",
    "quel1_profile",
    "quel3_profile",
    "refresh_clone",
    "sim_task_specs",
    "square_lattice_adjacency",
    "synthetic_device",
]

ValueFn = Callable[[TaskRun, ParamKey, Mapping[ParamKey, Any], Any, np.random.Generator], Any]
"""``(op, key, bound inputs, previous value, rng) -> new value`` of one written key."""

MUX_SIZE = 4
QUBITS_PER_CTRL = 8
CTRL_SLOTS = 4
QUBITS_PER_BOX = 16
MEMORY_MIB_PER_TARGET = 120.0
"""Host waveform memory one target needs, as Qubex reserves it."""

ACQUIRE_S = {
    "CheckRabi": 3.0,
    "CreateHPIPulse": 2.0,
    "CheckRamsey": 4.0,
    "CheckT1": 6.0,
    "CheckCrossResonance": 5.0,
}
ANALYZE_S = {"CheckT1": 1.0, "CheckCrossResonance": 1.5}


def square_lattice_adjacency(n: int) -> dict[str, frozenset[str]]:
    """``n`` qubits row-major on a square grid with nearest-neighbor couplings."""
    side = max(1, math.ceil(math.sqrt(n)))
    adjacency: dict[str, set[str]] = {str(i): set() for i in range(n)}
    for i in range(n):
        for j in (i + 1 if (i + 1) % side else -1, i + side):
            if 0 <= j < n:
                adjacency[str(i)].add(str(j))
                adjacency[str(j)].add(str(i))
    return {q: frozenset(nbrs) for q, nbrs in adjacency.items()}


def heavy_hex_adjacency(n: int) -> dict[str, frozenset[str]]:
    """``n`` qubits in heavy-hex rows: linear rows joined by bridge qubits every 4 columns,
    alternating offsets, truncated to the first ``n`` indices."""
    width = max(5, round(math.sqrt(n * 1.25)))
    edges: list[tuple[int, int]] = []
    previous: list[int] = []
    index = 0
    row_no = 0
    while index < n:
        if previous:
            offset = 0 if row_no % 2 else 2
            bridges = []
            for column in range(offset, width, 4):
                bridges.append((index, column))
                index += 1
            row = list(range(index, index + width))
            for bridge, column in bridges:
                edges.extend([(previous[column], bridge), (bridge, row[column])])
        else:
            row = list(range(index, index + width))
        index += width
        edges.extend(itertools.pairwise(row))
        previous = row
        row_no += 1
    adjacency: dict[str, set[str]] = {str(i): set() for i in range(n)}
    for a, b in edges:
        if a < n and b < n:
            adjacency[str(a)].add(str(b))
            adjacency[str(b)].add(str(a))
    return {q: frozenset(nbrs) for q, nbrs in adjacency.items()}


def synthetic_device(n: int, topology: str = "square") -> Device:
    """A chip with QuEL-like fixed wiring.

    Each qubit has its own drive line; four qubits share a MUX readout module (exclusive);
    eight share a control module with :data:`CTRL_SLOTS` sequencer slots (count); sixteen
    share a box whose LO band is a mode resource set by the batch that uses it.
    """
    if topology == "square":
        adjacency = square_lattice_adjacency(n)
    elif topology == "heavy_hex":
        adjacency = heavy_hex_adjacency(n)
    else:
        raise ValueError(f"unknown topology {topology!r}")
    resources: dict[str, ResourceSpec] = {}
    wiring: dict[tuple[str, str], frozenset[Claim]] = {}
    for i in range(n):
        qid = str(i)
        drive, ctrl = f"drive:{qid}", f"ctrl:{i // QUBITS_PER_CTRL}"
        box, readout = f"box:{i // QUBITS_PER_BOX}", f"ro:mux{i // MUX_SIZE}"
        resources[drive] = ResourceSpec(drive)
        resources[ctrl] = ResourceSpec(ctrl, "count", CTRL_SLOTS)
        resources[box] = ResourceSpec(box, "mode")
        resources[readout] = ResourceSpec(readout)
        wiring[(qid, "drive")] = frozenset({Claim(drive), Claim(ctrl), Claim(box)})
        wiring[(qid, "readout")] = frozenset({Claim(readout)})
    for mux in range(math.ceil(n / MUX_SIZE)):
        members = range(mux * MUX_SIZE, min(n, (mux + 1) * MUX_SIZE))
        wiring[(f"mux:{mux}", "*")] = frozenset(
            claim
            for i in members
            for role in ("drive", "readout")
            for claim in wiring[(str(i), role)]
        )
    return Device(f"{topology}-{n}q", resources, wiring, adjacency)


def device_couplings(device: Device) -> tuple[tuple[str, str], ...]:
    """Every edge of the device topology once, lower index first."""
    return tuple(
        sorted(
            {
                (a, b) if int(a) < int(b) else (b, a)
                for a, nbrs in device.adjacency.items()
                for b in nbrs
            },
            key=lambda e: (int(e[0]), int(e[1])),
        )
    )


def cross_region_couplings(device: Device) -> tuple[tuple[str, str], ...]:
    """Every other edge whose qubits sit in different boxes."""
    crossing = [
        e
        for e in device_couplings(device)
        if int(e[0]) // QUBITS_PER_BOX != int(e[1]) // QUBITS_PER_BOX
    ]
    return tuple(crossing[::2])


def quel1_profile() -> SimProfile:
    """Opaque QuEL-1: one op per hardware call, high setup cost, 120 MiB per target."""
    return SimProfile(
        name="quel1-opaque",
        max_batch_size=1,
        memory_mib_per_target=MEMORY_MIB_PER_TARGET,
        memory_budget_mib=16384.0,
        stage_fixed_s={"prepare": 0.8, "upload": 0.4, "arm_acquire": 0.1, "drain": 0.2},
        stage_per_target_s={"upload": 0.05},
        acquire_s_by_task=ACQUIRE_S,
        analyze_s_by_task=ANALYZE_S,
    )


def quel3_profile() -> SimProfile:
    """Multiplexed QuEL-3: up to 16 ops of one task call fused per call."""
    return SimProfile(
        name="quel3-mux",
        max_batch_size=16,
        memory_mib_per_target=MEMORY_MIB_PER_TARGET,
        memory_budget_mib=16384.0,
        max_acquire_targets=256,
        stage_fixed_s={"prepare": 0.5, "upload": 0.2, "arm_acquire": 0.05, "drain": 0.1},
        stage_per_target_s={"upload": 0.04, "drain": 0.01},
        acquire_s_by_task=ACQUIRE_S,
        analyze_s_by_task=ANALYZE_S,
    )


def full_chip_profile() -> SimProfile:
    """Full-chip batch backend: very large calls, expensive setup, one session layout."""
    return SimProfile(
        name="full-chip",
        max_batch_size=4096,
        memory_mib_per_target=MEMORY_MIB_PER_TARGET,
        memory_budget_mib=49152.0,
        shared_layout=True,
        stage_fixed_s={"prepare": 3.0, "upload": 1.0, "arm_acquire": 0.1, "drain": 0.5},
        stage_per_target_s={"upload": 0.01, "drain": 0.005},
        acquire_s_by_task=ACQUIRE_S,
        analyze_s_by_task=ANALYZE_S,
    )


PROFILES: dict[str, Callable[[], SimProfile]] = {
    "quel1-opaque": quel1_profile,
    "quel3-mux": quel3_profile,
    "full-chip": full_chip_profile,
}
POLICIES: dict[str, Callable[[], Policy]] = {
    "serial": SerialPolicy,
    "step": StepPolicy,
    "batch": BatchPolicy,
    "wavefront": WavefrontPolicy,
}


def sim_task_specs(ttl_s: float | None = None) -> tuple[TaskSpec, ...]:
    specs = (
        TaskSpec("CheckRabi", reads=("qubit_frequency",), writes=("rabi_amplitude",)),
        TaskSpec("CreateHPIPulse", reads=("rabi_amplitude",), writes=("hpi_amplitude",)),
        TaskSpec("CheckRamsey", reads=("hpi_amplitude",), writes=("ramsey_detuning",)),
        TaskSpec("CheckT1", reads=("hpi_amplitude",), writes=("t1",)),
        TaskSpec(
            "CheckCrossResonance",
            reads=("control.hpi_amplitude", "target.hpi_amplitude"),
            writes=("cr_amplitude",),
        ),
    )
    return tuple(replace(s, default_ttl_s=ttl_s) for s in specs)


def homogeneous_workload(device: Device, ttl_s: float | None = None) -> CalibrationPlan:
    """The same one-qubit chain on every qubit."""
    qubits = device_qubits(device)
    return (
        PlanBuilder("homogeneous")
        .add_1q("rabi", qubits, [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse")])
        .add_1q("coherence", qubits, [TaskCall("CheckRamsey"), TaskCall("CheckT1")])
        .build(sim_task_specs(ttl_s))
    )


def heterogeneous_workload(device: Device, ttl_s: float | None = 4 * 3600.0) -> CalibrationPlan:
    """The one-qubit chain, then cross-resonance on couplings that cross box boundaries."""
    qubits = device_qubits(device)
    return (
        PlanBuilder("heterogeneous")
        .add_1q("rabi", qubits, [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse")])
        .add_1q("coherence", qubits, [TaskCall("CheckRamsey"), TaskCall("CheckT1")])
        .add_2q("cr", cross_region_couplings(device), [TaskCall("CheckCrossResonance")])
        .build(sim_task_specs(ttl_s))
    )


def refresh_clone(op: TaskRun, round_no: int) -> TaskRun:
    """A copy of ``op`` that re-measures it in refresh round ``round_no``."""
    return replace(op, op_id=f"{op.op_id.split('~', 1)[0]}~r{round_no}")


@dataclass(frozen=True)
class SimConfig:
    """Synthetic noise, faults and drift. Every draw comes from one seeded generator."""

    seed: int = 0
    duration_noise: float = 0.05
    slow_qubit_fraction: float = 0.0
    slow_qubits: tuple[str, ...] = ()
    slow_factor: float = 3.0
    failure_prob: float = 0.0
    ambiguous_fault_prob: float = 0.0
    drift_invalidate_prob: float = 0.0
    """How often a re-measured value drifted so far that what was computed from the old one is
    invalidated."""
    max_attempts: int = 3
    max_refresh_rounds: int = 3
    horizon_s: float = 30 * 24 * 3600.0


@dataclass(frozen=True)
class SimulationMetrics:
    makespan_s: float
    t_ready_s: float | None
    valid_fraction: float
    avg_dispatch_us: float
    p99_dispatch_us: float
    peak_memory_mib: float
    resource_utilization: Mapping[str, float]
    feasibility_report: FeasibilityReport
    status_counts: Mapping[str, int]
    refresh_rounds: int
    dispatches: int
    event_digest: str
    quarantined: tuple[str, ...] = ()
    final_values: Mapping[ParamKey, Any] = field(default_factory=dict, repr=False)

    def mean_utilization(self, prefix: str) -> float:
        values = [u for r, u in self.resource_utilization.items() if r.startswith(prefix)]
        return sum(values) / len(values) if values else 0.0


def expiring_inputs(engine: Scheduler, op: TaskRun, now: float) -> tuple[ParamKey, ...]:
    """Recorded inputs of ``op`` that are invalidated, or that expire before ``op`` run
    alone from ``now`` would finish acquiring: what a refresh must renew first."""
    state = engine.state(op.op_id)
    assert state is not None
    horizon = now + engine.profile.acquire_end_s(state.info.targets, state.info.acquire_s)
    found: list[ParamKey] = []
    for key in engine.relevant_reads(op, lambda k: engine.store.value(k) is not None):
        record = engine.store.current(key)
        if record is None:
            continue
        expiring = record.expires_at is not None and record.expires_at <= horizon
        if record.invalidated_by is not None or expiring:
            found.append(key)
    return tuple(found)


def device_qubits(device: Device) -> tuple[str, ...]:
    """Every qubit of ``device``: its topology's, then its wiring's, in order."""
    found = dict.fromkeys(device.adjacency)
    for site, _role in device.wiring:
        found.update(dict.fromkeys(TargetId(site).qubits))
    return tuple(found)


class Simulator:
    """Discrete-event run of one plan on one device, profile and policy."""

    def __init__(
        self,
        device: Device,
        profile: SimProfile,
        policy: Policy,
        *,
        crosstalk: CrosstalkRule | None = None,
        config: SimConfig | None = None,
        value_fn: ValueFn | None = None,
    ) -> None:
        self.device = device
        self.profile = profile
        self.policy = policy
        self.config = config or SimConfig()
        self.scheduler = Scheduler(
            device,
            profile,
            store=ParamStore(),
            crosstalk=crosstalk,
            max_attempts=self.config.max_attempts,
        )
        self._value_fn = value_fn or self._drift_value
        self._rng = np.random.default_rng(self.config.seed)
        self._slow = {
            q: self.config.slow_factor
            for q in device_qubits(device)
            if self._rng.random() < self.config.slow_qubit_fraction or q in self.config.slow_qubits
        }
        self._heap: list[tuple[float, int, str, str]] = []
        self._seq = itertools.count()
        self._batches: dict[str, Batch] = {}
        self._last_commit: float | None = None
        self._producers: dict[ParamKey, str] = {}

    def _drift_value(
        self,
        op: TaskRun,
        key: ParamKey,
        inputs: Mapping[ParamKey, Any],
        previous: Any,
        rng: np.random.Generator,
    ) -> Any:
        if previous is None:
            return round(float(rng.random()), 9)
        return round(float(previous) + 0.005, 9)

    def _noise(self) -> float:
        return max(0.2, 1.0 + self.config.duration_noise * float(self._rng.standard_normal()))

    def _hardware_duration(self, batch: Batch) -> float:
        """Stage costs with noise; a slow qubit stretches only its own acquisition, which
        the whole fused call then waits for."""
        acquire_s = max(
            self.profile.acquire_s(op)
            * max((self._slow.get(q, 1.0) for q in op.qubits), default=1.0)
            for op in batch.ops
        )
        targets = sum(max(1, len(op.qubits)) for op in batch.ops)
        stages = self.profile.stage_durations(targets, acquire_s)
        return sum(stages.values()) * self._noise()

    def _push(self, at: float, kind: str, ident: str) -> None:
        heapq.heappush(self._heap, (at, next(self._seq), kind, ident))

    def _batch_duration(self, batch: Batch) -> float:
        """The hardware call, then the slowest op's analysis and the commit: the batch
        holds its claims until it completes as a whole."""
        analyze = max(self.profile.estimate_analyze_duration(op) for op in batch.ops)
        return self._hardware_duration(batch) + analyze * self._noise() + self.profile.commit_s

    def _complete(self, batch_id: str, now: float) -> None:
        engine = self.scheduler
        cfg = self.config
        batch = self._batches.pop(batch_id)
        if self._rng.random() < cfg.ambiguous_fault_prob:
            engine.complete_batch(batch_id, {}, now, ambiguous=True)
            return
        outcomes: dict[str, OpOutcome] = {}
        for op in batch.ops:
            if self._rng.random() < cfg.failure_prob:
                outcomes[op.op_id] = OpOutcome("failed", error="simulated failure")
                continue
            inputs = engine.bound_inputs(op.op_id)
            published = {
                key: self._value_fn(op, key, inputs, engine.store.value(key), self._rng)
                for key in sorted(op.writes)
            }
            outcomes[op.op_id] = OpOutcome("succeeded", published=published)
        engine.complete_batch(batch_id, outcomes, now)
        for op_id, outcome in outcomes.items():
            self._producers.update(dict.fromkeys(outcome.published, op_id))
        for key in sorted(key for outcome in outcomes.values() for key in outcome.published):
            if engine.store.version(key) > 1 and self._rng.random() < cfg.drift_invalidate_prob:
                self._invalidate_computed_from(key)
        if any(engine.status(op.op_id) == "succeeded" for op in batch.ops):
            self._last_commit = now

    def _invalidate_computed_from(self, key: ParamKey) -> None:
        store = self.scheduler.store
        current = store.version(key)
        for dependent in store.values():
            if store.ancestry(dependent).get(key, current) < current:
                store.invalidate(dependent, by="drift")

    def _producer(self, key: ParamKey) -> TaskRun | None:
        """The succeeded op whose output is the key's current value, to re-measure it.

        The latest submitted writer may be a waiting read-modify-write op that cannot run
        until the key is fresh again, so the op that published it last is asked first.
        """
        engine = self.scheduler
        candidates = [self._producers[key]] if key in self._producers else []
        latest = engine.writer_op(key)
        if latest is not None:
            candidates.append(latest.op_id)
        for op_id in candidates:
            state = engine.state(op_id)
            if state is not None and state.status == "succeeded":
                return state.op
        return None

    def _refresh(self, required: Sequence[ParamKey], now: float, round_no: int) -> bool:
        """Re-measure writers of expired or invalidated keys, and stale writers upstream.

        Besides the final snapshot, every ready op that cannot start because an input would
        expire before its acquisition ends (or was invalidated) gets that input renewed.
        """
        engine = self.scheduler
        store = engine.store
        validity = store.validate_snapshot(required, now)
        stack = list(validity.expired + validity.invalidated)
        for waiting in engine.ready_ops():
            stack.extend(expiring_inputs(engine, waiting, now))
        chosen: dict[str, TaskRun] = {}
        while stack:
            writer = self._producer(stack.pop())
            if writer is None or writer.op_id in chosen:
                continue
            chosen[writer.op_id] = writer
            horizon = now + 2 * estimate_s(engine, writer)
            stack.extend(
                k
                for k in writer.reads
                if store.current(k) is not None and not store.is_valid(k, horizon)
            )
        ordered = sorted(chosen.values(), key=lambda o: engine.index(o.op_id))
        engine.submit([refresh_clone(op, round_no) for op in ordered], now, refresh=True)
        return bool(ordered)

    def run(
        self, ops: Sequence[TaskRun], required: Iterable[ParamKey] | None = None
    ) -> SimulationMetrics:
        engine = self.scheduler
        cfg = self.config
        ops = tuple(ops)
        keys = required if required is not None else (k for op in ops for k in sorted(op.writes))
        required_keys = tuple(dict.fromkeys(keys))
        engine.submit(ops, 0.0)
        now = 0.0
        t_ready: float | None = None
        rounds = 0
        latencies: list[float] = []
        dispatched_at = -1
        while True:
            while self._heap and self._heap[0][0] <= now:
                _at, _seq, _kind, ident = heapq.heappop(self._heap)
                self._complete(ident, now)
            if engine.revision != dispatched_at:
                started = time.perf_counter()
                batches = engine.dispatch(self.policy, now)
                latencies.append((time.perf_counter() - started) * 1e6)
                dispatched_at = engine.revision
                for batch in batches:
                    self._batches[batch.batch_id] = batch
                    self._push(now + self._batch_duration(batch), "complete", batch.batch_id)
            if self._heap:
                now = self._heap[0][0]
                if now > cfg.horizon_s:
                    break
                continue
            last = self._last_commit
            if last is not None and engine.store.validate_snapshot(required_keys, last).valid:
                t_ready = last
                break
            if rounds >= cfg.max_refresh_rounds or not self._refresh(
                required_keys, now, rounds + 1
            ):
                break
            rounds += 1
        makespan = now
        ordered = sorted(latencies)
        p99 = ordered[min(len(ordered) - 1, math.ceil(0.99 * len(ordered)) - 1)] if ordered else 0.0
        return SimulationMetrics(
            makespan_s=makespan,
            t_ready_s=t_ready,
            valid_fraction=engine.store.validate_snapshot(required_keys, makespan).ratio,
            avg_dispatch_us=sum(latencies) / len(latencies) if latencies else 0.0,
            p99_dispatch_us=p99,
            peak_memory_mib=engine.tracker.peak.get(HOST_MEMORY, 0.0),
            resource_utilization={
                r: busy / makespan for r, busy in sorted(engine.busy_s.items()) if makespan > 0
            },
            feasibility_report=analyze_feasibility(ops, self.device, self.profile),
            status_counts=engine.counts(),
            refresh_rounds=rounds,
            dispatches=len(latencies),
            event_digest=engine.events.digest(),
            quarantined=tuple(sorted(engine.tracker.quarantined)),
            final_values=engine.store.values(),
        )


def _hours(seconds: float | None) -> str:
    return "-" if seconds is None else f"{seconds / 3600:.2f}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", type=int, nargs="+", default=[64, 144, 1024])
    parser.add_argument("--topology", choices=("square", "heavy_hex"), default="square")
    parser.add_argument(
        "--workload", choices=("heterogeneous", "homogeneous"), default="heterogeneous"
    )
    parser.add_argument("--profiles", nargs="+", choices=sorted(PROFILES), default=list(PROFILES))
    parser.add_argument("--policies", nargs="+", choices=sorted(POLICIES), default=list(POLICIES))
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    config = SimConfig(
        seed=args.seed,
        duration_noise=0.1,
        slow_qubit_fraction=0.1,
        drift_invalidate_prob=0.1,
        max_attempts=6,
    )
    columns = (
        ("qubits", 6), ("ops", 6), ("profile", 13), ("policy", 13), ("makespan_h", 10),
        ("t_ready_h", 9), ("valid%", 7), ("avg_us", 8), ("p99_us", 9), ("peak_MiB", 9),
        ("ro_util%", 8), ("rho_ok", 6),
    )  # fmt: skip
    header = " ".join(name.rjust(width) for name, width in columns)
    out = sys.stdout
    out.write(f"workload={args.workload} topology={args.topology} seed={args.seed}\n")
    out.write(header + "\n" + "-" * len(header) + "\n")
    for size in args.sizes:
        device = synthetic_device(size, args.topology)
        plan = (
            heterogeneous_workload(device)
            if args.workload == "heterogeneous"
            else homogeneous_workload(device)
        )
        crosstalk = DistanceRule({"CheckCrossResonance": 3}, device)
        for profile_name in args.profiles:
            for policy_name in args.policies:
                metrics = Simulator(
                    device,
                    PROFILES[profile_name](),
                    POLICIES[policy_name](),
                    crosstalk=crosstalk,
                    config=config,
                ).run(plan.ops, plan.writes)
                cells = (
                    size, len(plan.ops), profile_name, policy_name, _hours(metrics.makespan_s),
                    _hours(metrics.t_ready_s), f"{100 * metrics.valid_fraction:.1f}",
                    f"{metrics.avg_dispatch_us:.0f}", f"{metrics.p99_dispatch_us:.0f}",
                    f"{metrics.peak_memory_mib:.0f}", f"{100 * metrics.mean_utilization('ro:'):.1f}",
                    "yes" if metrics.feasibility_report.feasible else "no",
                )  # fmt: skip
                row = " ".join(str(c).rjust(w) for c, (_n, w) in zip(cells, columns, strict=True))
                out.write(row + "\n")
                out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
