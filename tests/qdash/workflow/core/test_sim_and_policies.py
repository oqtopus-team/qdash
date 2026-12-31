"""Same-engine simulation: profiles, policies, determinism, drift, and 1024Q scale."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from typing_extensions import override

from qdash.workflow.core.operation import HOST_MEMORY, TaskRun
from qdash.workflow.core.plan import PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.policy import BatchPolicy, Context, SerialPolicy

from ._sim import (
    SimConfig,
    Simulator,
    cross_region_couplings,
    device_qubits,
    full_chip_profile,
    heavy_hex_adjacency,
    heterogeneous_workload,
    homogeneous_workload,
    main,
    quel1_profile,
    quel3_profile,
    square_lattice_adjacency,
    synthetic_device,
)
from ._sim_crosstalk import DistanceRule
from ._sim_policies import PriorityPolicy, StepPolicy, WavefrontPolicy, estimate_s
from .helpers import hashed_value, line_device, op, profile

HETEROGENEOUS = SimConfig(
    duration_noise=0.1,
    slow_qubit_fraction=0.1,
    drift_invalidate_prob=0.1,
    max_attempts=6,
)


def heterogeneous(seed: int) -> SimConfig:
    return replace(HETEROGENEOUS, seed=seed)


def simulate(device, prof, policy, plan, config=None, **kwargs):
    return Simulator(device, prof, policy, config=config, **kwargs).run(plan.ops, plan.writes)


def test_square_and_heavy_hex_generators():
    square = square_lattice_adjacency(16)
    assert square["5"] == {"1", "4", "6", "9"}
    assert square["3"] == {"2", "7"}
    heavy = heavy_hex_adjacency(144)
    assert len(heavy) == 144
    assert max(len(n) for n in heavy.values()) <= 3
    assert all(a in heavy[b] for a, nbrs in heavy.items() for b in nbrs)
    big = synthetic_device(2048, "heavy_hex")
    assert len(device_qubits(big)) == 2048
    assert big.op_claims(op("a", ["2047"]))


def test_same_workload_runs_unchanged_across_contrasting_profiles():
    device = synthetic_device(16)
    plan = heterogeneous_workload(device, ttl_s=None)
    digest = plan.digest
    outcomes = []
    for factory in (quel1_profile, quel3_profile, full_chip_profile):
        metrics = simulate(device, factory(), WavefrontPolicy(), plan, value_fn=hashed_value)
        assert metrics.status_counts == {"succeeded": len(plan.ops)}
        assert metrics.t_ready_s == pytest.approx(metrics.makespan_s, abs=1.0)
        outcomes.append(metrics)
    assert plan.digest == digest
    assert outcomes[0].final_values == outcomes[1].final_values == outcomes[2].final_values
    assert len({round(m.makespan_s, 3) for m in outcomes}) == 3


@pytest.mark.parametrize("factory", [quel3_profile, full_chip_profile])
def test_full_chip_batching_wins_on_homogeneous_batch_capable_workload(factory):
    device = synthetic_device(64)
    plan = homogeneous_workload(device)
    spans = {
        name: simulate(device, factory(), policy, plan).makespan_s
        for name, policy in (
            ("serial", SerialPolicy()),
            ("barrier", StepPolicy()),
            ("full", BatchPolicy()),
        )
    }
    assert spans["full"] < 0.75 * spans["barrier"] < spans["serial"]


@pytest.mark.parametrize("factory", [quel3_profile, full_chip_profile])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_wavefront_beats_step_barrier_on_heterogeneous_cr_workload(factory, seed):
    device = synthetic_device(64)
    plan = heterogeneous_workload(device)
    crosstalk = DistanceRule({"CheckCrossResonance": 3}, device)
    config = heterogeneous(seed)
    wave = simulate(device, factory(), WavefrontPolicy(), plan, config, crosstalk=crosstalk)
    barrier = simulate(device, factory(), StepPolicy(), plan, config, crosstalk=crosstalk)
    assert wave.makespan_s < barrier.makespan_s
    assert wave.t_ready_s is not None


# On opaque QuEL-1 the shared readout modules bound both policies once a step's calls run
# in order on each target, and a batch holds them through its analysis, so the wavefront
# gains nothing there and must only never lose; QuEL-3 batching shows the gain clearly.
@pytest.mark.parametrize(("factory", "ratio"), [(quel1_profile, 1.0), (quel3_profile, 0.75)])
def test_wavefront_lets_fast_regions_run_ahead_of_a_slow_one(factory, ratio):
    device = synthetic_device(48)
    plan = heterogeneous_workload(device, ttl_s=None)
    assert cross_region_couplings(device)
    slow_box = tuple(str(q) for q in range(16))
    config = SimConfig(slow_qubits=slow_box, slow_factor=4.0, duration_noise=0.0)
    wave = simulate(device, factory(), WavefrontPolicy(), plan, config)
    barrier = simulate(device, factory(), StepPolicy(), plan, config)
    assert wave.makespan_s <= ratio * barrier.makespan_s


def test_same_seed_replays_identically_and_seed_matters():
    device = synthetic_device(36)
    plan = heterogeneous_workload(device)
    config = heterogeneous(11)
    first = simulate(device, quel3_profile(), WavefrontPolicy(), plan, config)
    again = simulate(device, quel3_profile(), WavefrontPolicy(), plan, config)
    assert first.event_digest == again.event_digest
    assert first.makespan_s == again.makespan_s
    assert first.final_values == again.final_values
    other = heterogeneous(12)
    assert simulate(device, quel3_profile(), WavefrontPolicy(), plan, other).event_digest != (
        first.event_digest
    )


def test_ttl_shorter_than_serial_makespan_never_reaches_a_valid_snapshot():
    device = line_device(8, mux_size=1)
    specs = [TaskSpec("T", writes=("x",), default_ttl_s=10.0)]
    plan = PlanBuilder().add_1q("s", [str(i) for i in range(8)], [TaskCall("T")]).build(specs)
    config = SimConfig(max_refresh_rounds=2)
    serial = simulate(device, profile(), SerialPolicy(), plan, config)
    assert serial.t_ready_s is None
    assert serial.refresh_rounds == 2
    assert serial.valid_fraction < 1.0
    parallel = simulate(device, profile(), BatchPolicy(), plan, config)
    assert parallel.t_ready_s is not None
    assert parallel.valid_fraction == 1.0


def test_refresh_rounds_restore_expired_and_invalidated_facts():
    device = line_device(4, mux_size=1)
    specs = [
        TaskSpec("A", writes=("a",), default_ttl_s=6.0, tolerance=0.01),
        TaskSpec("B", reads=("a",), writes=("b",), tolerance=0.01),
    ]
    plan = (
        PlanBuilder()
        .add_1q("a", ["0"], [TaskCall("A")])
        .add_1q("b", ["0"], [TaskCall("B")])
        .add_1q("slow", ["1", "2"], [TaskCall("B", call_id="filler")])
        .build(specs)
    )
    metrics = simulate(
        device,
        profile(),
        SerialPolicy(),
        plan,
        SimConfig(drift_invalidate_prob=1.0, max_refresh_rounds=4),
    )
    assert metrics.refresh_rounds >= 1
    assert metrics.t_ready_s is not None


def test_rank_policy_is_a_ten_line_extension_point():
    class ShortestFirst(PriorityPolicy):
        @override
        def rank(self, op: TaskRun, view: Context) -> tuple[Any, ...]:
            return (estimate_s(view.scheduler, op), view.scheduler.index(op.op_id))

    device = synthetic_device(16)
    plan = heterogeneous_workload(device, ttl_s=None)
    metrics = simulate(device, quel3_profile(), ShortestFirst(), plan)
    assert metrics.status_counts == {"succeeded": len(plan.ops)}


@pytest.mark.parametrize("contended", [False, True])
def test_1024q_scaling_smoke(contended):
    device = synthetic_device(1024)
    if contended:
        plan = heterogeneous_workload(device, ttl_s=None)
        prof, policy = quel3_profile(), WavefrontPolicy()
        crosstalk = DistanceRule({"CheckCrossResonance": 3}, device)
    else:
        plan = homogeneous_workload(device)
        prof, policy, crosstalk = full_chip_profile(), BatchPolicy(), None
    metrics = simulate(device, prof, policy, plan, crosstalk=crosstalk)
    budget = prof.memory_budget_mib or 0.0
    assert metrics.status_counts == {"succeeded": len(plan.ops)}
    assert metrics.t_ready_s is not None
    assert metrics.peak_memory_mib <= budget
    assert metrics.peak_memory_mib > 0.9 * budget
    assert metrics.avg_dispatch_us < 20_000
    assert metrics.p99_dispatch_us < 200_000
    assert metrics.resource_utilization[HOST_MEMORY] > 0.3
    assert metrics.feasibility_report.feasible


def test_cli_writes_a_policy_table(capsys):
    assert main(["--sizes", "16", "--policies", "serial", "wavefront"]) == 0
    out = capsys.readouterr().out
    assert "makespan_h" in out
    assert out.count("wavefront") == 3
