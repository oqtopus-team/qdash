"""Device model, control profile, PlanBuilder lowering and plan-level checks."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.workflow.core.engine import Engine
from qdash.workflow.core.model import (
    BARRIER_TASK,
    CHIP_SCOPE,
    HOST_MEMORY,
    SHARED_SCOPE,
    Batch,
    Claim,
    Device,
    HardwareProfile,
    ResourceSpec,
    TargetId,
)
from qdash.workflow.core.plan import PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.state import derive_rw_dependencies

from ._sim_crosstalk import distance
from ._sim_model import SimProfile, analyze_feasibility
from .helpers import line_device, op, profile

CORE_SOURCES = Path(__file__).resolve().parents[4] / "src" / "qdash" / "workflow" / "core"
FORBIDDEN_IMPORTS = (
    "prefect",
    "pymongo",
    "bunnet",
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.workflow.service",
    "qdash.workflow.engine",
    "qdash_",
)
"""Runtime coupling V2 must not have; ``qdash.plugin_sdk`` (pure contracts) is allowed."""

SPECS = (
    TaskSpec("CheckRabi", reads=("qubit_frequency",), writes=("rabi_amplitude",)),
    TaskSpec("CreateHPIPulse", reads=("rabi_amplitude",), writes=("hpi_amplitude",)),
    TaskSpec(
        "CheckCR",
        reads=("control.hpi_amplitude", "target.hpi_amplitude"),
        writes=("cr_amplitude",),
    ),
    TaskSpec("CheckRamsey", reads=("hpi_amplitude",), writes=("t2_star", "chip.ramsey_count")),
)


def test_the_core_imports_no_runtime_coupling():
    scanned = sorted(CORE_SOURCES.rglob("*.py"))
    assert {"adapter.py", "engine.py", "policy.py"} <= {p.name for p in scanned}
    for path in scanned:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                names = [node.module]
            for name in names:
                assert not name.startswith(FORBIDDEN_IMPORTS), f"{path.name} imports {name}"


@pytest.mark.parametrize(
    ("site", "kind", "qubits"),
    [
        (TargetId.qubit(3), "qubit", ("3",)),
        (TargetId.coupling(0, 1), "coupling", ("0", "1")),
        (TargetId.mux(2), "mux", ()),
    ],
)
def test_site_identity(site, kind, qubits):
    assert site.kind == kind
    assert site.qubits == qubits


def test_resource_spec_rejects_inconsistent_capacity():
    with pytest.raises(ValueError, match="capacity 1"):
        ResourceSpec("x", "exclusive", 2)
    with pytest.raises(ValueError, match="integer"):
        ResourceSpec("x", "count", 1.5)


def test_known_op_claims_roles_qubit_locks_and_shared_scope():
    device = line_device(4)
    claims = device.op_claims(op("a", ["2"]))
    assert {c.resource for c in claims} == {
        "qubit:2",
        "drive:2",
        "ro:1",
        CHIP_SCOPE,
    }
    assert Claim(CHIP_SCOPE, mode=SHARED_SCOPE) in claims


def test_coupling_claims_union_of_its_qubits():
    device = line_device(4)
    resources = {c.resource for c in device.op_claims(op("cr", ["1-2"]))}
    assert {"drive:1", "drive:2", "ro:0", "ro:1", "qubit:1", "qubit:2"} <= resources


@pytest.mark.parametrize(
    "unknown", [op("x", ["99"]), op("y", ["mux:7"]), op("z", ["0"], roles=("pump",))]
)
def test_unmapped_site_or_role_runs_alone_on_the_whole_chip(unknown):
    device = line_device(4)
    claims = device.op_claims(unknown)
    assert Claim(CHIP_SCOPE, mode=f"exclusive:{unknown.op_id}") in claims
    assert Claim(CHIP_SCOPE, mode=SHARED_SCOPE) not in claims
    assert {Claim(f"qubit:{q}") for q in unknown.qubits} <= claims
    engine = Engine(device, profile())
    known = op("known", ["1"])
    engine.submit([unknown, known])
    engine.admit(Batch("b-unknown", (unknown,), unknown.mode), 0.0)
    assert not engine.can_admit(Batch("b-known", (known,), known.mode), 0.0)


def test_from_wiring_ir_bridges_modules_by_role_and_conflicts_shared_modules():
    ir = wiring_rows_to_ir(
        [
            {"mux": 0, "read_out": "R21B-5", "ctrl": ["Q73A-1"]},
            {"mux": 1, "read_out": "R21B-6", "ctrl": ["Q73A-2"]},
            {"mux": 2, "read_out": "R30B-1", "ctrl": ["Q80A-1"]},
        ]
    )
    device = Device.from_wiring_ir(
        ir, {"0": 0, "4": 1, "8": 2}, adjacency={"0": ["4"], "4": ["0", "8"], "8": ["4"]}
    )
    assert device.claims_for("0", "readout") == frozenset({Claim("module:read_out:R21B")})
    assert device.claims_for("0", "drive") == frozenset({Claim("module:ctrl:Q73A")})
    assert device.claims_for("mux:2", "drive") == frozenset(
        {Claim("module:read_out:R30B"), Claim("module:ctrl:Q80A")}
    )
    assert distance(device, "0", "8") == 2.0
    engine = Engine(device, profile())
    a, b, c = op("a", ["0"]), op("b", ["4"]), op("c", ["8"])
    engine.submit([a, b, c])
    engine.admit(Batch("ba", (a,)), 0.0)
    assert "module:" in engine.can_admit(Batch("bb", (b,)), 0.0).reason
    assert engine.can_admit(Batch("bc", (c,)), 0.0)
    unmapped = device.op_claims(op("u", ["5"]))
    assert unmapped == frozenset({Claim("qubit:5"), Claim(CHIP_SCOPE, mode="exclusive:u")})


def test_control_profile_costs_amortize_over_batch():
    prof = SimProfile(
        "p",
        max_batch_size=8,
        stage_fixed_s={"prepare": 2.0, "upload": 1.0},
        stage_per_target_s={"upload": 0.1},
        acquire_s_by_task={"Slow": 5.0},
        default_acquire_s=1.0,
        analyze_s_by_task={"Slow": 2.0},
    )
    single = op("a", ["0"])
    ops = [op(str(i), [str(i)]) for i in range(4)]
    assert prof.estimate_hardware_duration([single]) == pytest.approx(2.0 + 1.1 + 1.0)
    assert prof.estimate_hardware_duration(ops) < 4 * prof.estimate_hardware_duration([single])
    slow = op("s", ["5"], task="Slow")
    assert prof.estimate_hardware_duration([single, slow]) == pytest.approx(3.0 + 0.2 + 5.0)
    assert prof.estimate_analyze_duration(slow) == 2.0
    assert prof.batch_compatibility_key(single) != prof.batch_compatibility_key(slow)
    with pytest.raises(ValueError, match="unknown stages"):
        HardwareProfile("bad", stage_fixed_s={"compile": 1.0})


def test_profile_declares_host_resources_and_claims():
    prof = profile(memory_mib_per_target=120.0, memory_budget_mib=1000.0, max_acquire_targets=16)
    specs = prof.resource_specs()
    assert specs[HOST_MEMORY].kind == "budget"
    assert specs[HOST_MEMORY].capacity == 1000.0
    claims = {c.resource: c.amount for c in prof.host_claims(op("cr", ["0-1"]))}
    assert claims[HOST_MEMORY] == 240.0


def test_recipe_lowers_steps_to_canonical_ops_with_resolved_keys():
    plan = (
        PlanBuilder("bring-up")
        .add_1q("pulses", [0, 1], [TaskCall("CheckRabi"), TaskCall("CreateHPIPulse")])
        .add_2q("cr", [(0, 1)], [TaskCall("CheckCR", on_failure="continue")])
        .build(SPECS)
    )
    assert [o.op_id for o in plan.ops] == [
        "pulses:CheckRabi@0",
        "pulses:CreateHPIPulse@0",
        "pulses:CheckRabi@1",
        "pulses:CreateHPIPulse@1",
        "cr:CheckCR@0-1",
    ]
    cr = plan.ops[-1]
    assert cr.reads == {("0", "hpi_amplitude"), ("1", "hpi_amplitude")}
    assert cr.writes == {("0-1", "cr_amplitude")}
    assert cr.on_failure == "continue"
    assert plan.dependencies[cr.op_id] == {"pulses:CreateHPIPulse@0", "pulses:CreateHPIPulse@1"}
    assert plan.dependencies["pulses:CheckRabi@1"] == frozenset()
    assert ("0-1", "cr_amplitude") in plan.writes


def test_steps_are_not_barriers_but_explicit_barrier_is():
    specs = {s.name: s for s in SPECS}
    plan = (
        PlanBuilder()
        .add_1q("rabi", [0, 1], [TaskCall("CheckRabi")])
        .add_1q("hpi", [0], [TaskCall("CreateHPIPulse")])
        .build(specs)
    )
    assert plan.dependencies["hpi:CreateHPIPulse@0"] == {"rabi:CheckRabi@0"}
    fenced = (
        PlanBuilder()
        .add_1q("rabi", [0, 1], [TaskCall("CheckRabi")])
        .barrier()
        .add_1q("hpi", [0], [TaskCall("CreateHPIPulse")])
        .build(specs)
    )
    barrier = next(o for o in fenced.ops if o.task_name == BARRIER_TASK)
    assert fenced.dependencies[barrier.op_id] == {"rabi:CheckRabi@0", "rabi:CheckRabi@1"}
    assert barrier.op_id in fenced.dependencies["hpi:CreateHPIPulse@0"]


def test_same_task_twice_in_a_step_needs_distinct_call_ids():
    recipe = PlanBuilder()
    with pytest.raises(ValueError, match="repeats a call_id"):
        recipe.add_1q("ramsey", [0], [TaskCall("CheckRamsey"), TaskCall("CheckRamsey")])
    plan = (
        PlanBuilder()
        .add_1q(
            "ramsey",
            [0],
            [
                TaskCall("CheckRamsey", call_id="coarse", run={"detuning": 1.0}),
                TaskCall("CheckRamsey", call_id="fine", run={"detuning": 0.1}),
            ],
        )
        .build(SPECS)
    )
    coarse, fine = plan.ops
    assert coarse.run_params == {"detuning": 1.0}
    assert plan.dependencies[fine.op_id] == {coarse.op_id}


def test_recipe_rejects_unknown_task_duplicate_step_and_bad_scope():
    with pytest.raises(ValueError, match="no TaskSpec"):
        PlanBuilder().add_1q("x", [0], [TaskCall("Nope")]).build(SPECS)
    with pytest.raises(ValueError, match="already in the recipe"):
        PlanBuilder().add_1q("x", [0], [TaskCall("CheckRabi")]).add_1q(
            "x", [1], [TaskCall("CheckRabi")]
        )
    with pytest.raises(ValueError, match="coupling"):
        PlanBuilder().add_1q("x", [0], [TaskCall("CheckCR")]).build(SPECS)


def test_plan_digest_is_stable_and_content_addressed():
    def build(ttl: float | None):
        return PlanBuilder().add_1q("rabi", [0, 1], [TaskCall("CheckRabi", ttl_s=ttl)]).build(SPECS)

    assert build(None).digest == build(None).digest
    assert build(None).digest != build(3600.0).digest
    assert build(3600.0).ops[0].validity_ttl_s == 3600.0


def test_rw_dependencies_cover_raw_war_waw():
    k = ("0", "x")
    w1 = op("w1", ["0"], writes=[k])
    r1 = op("r1", ["1"], reads=[k])
    r2 = op("r2", ["2"], reads=[k])
    w2 = op("w2", ["3"], writes=[k])
    r3 = op("r3", ["1"], reads=[k])
    deps = derive_rw_dependencies([w1, r1, r2, w2, r3])
    assert deps["r1"] == {"w1"}
    assert deps["w2"] == {"w1", "r1", "r2"}
    assert deps["r3"] == {"w2"}


def test_rw_dependencies_stay_linear_in_accesses():
    k = ("0", "x")
    readers = [op(f"r{i}", [str(i)], reads=[k]) for i in range(2000)]
    writers = [op(f"w{i}", ["0"], writes=[k]) for i in range(3)]
    deps = derive_rw_dependencies([*readers, *writers])
    assert len(deps["w0"]) == 2000
    assert deps["w1"] == {"w0"}
    assert sum(len(v) for v in deps.values()) == 2000 + 2


def test_feasibility_flags_refresh_load_above_capacity():
    device = line_device(4)
    prof = profile(stage_fixed_s={"prepare": 1.0}, default_acquire_s=1.0)
    hot = [op(f"q0-{i}", ["0"], validity_ttl_s=10.0) for i in range(6)]
    report = analyze_feasibility(hot, device, prof)
    assert not report.feasible
    assert report.loads["qubit:0"] == pytest.approx(6 * 2.0 / 10.0)
    assert report.bottlenecks[0][0] in report.infeasible
    assert {"qubit:0", "drive:0", "ro:0"} <= set(report.infeasible)
    relaxed = analyze_feasibility([op("a", ["0"], validity_ttl_s=100.0)], device, prof)
    assert relaxed.feasible
    assert analyze_feasibility([op("b", ["0"])], device, prof).loads == {}


def test_feasibility_counts_budget_amounts():
    prof = profile(memory_mib_per_target=120.0, memory_budget_mib=200.0)
    ops = [op(str(i), [str(i)], validity_ttl_s=2.0) for i in range(4)]
    report = analyze_feasibility(ops, line_device(4), prof)
    assert report.loads[HOST_MEMORY] == pytest.approx(4 * 120.0 * 2.0 / 2.0)
    assert HOST_MEMORY in report.infeasible


def test_task_spec_settings_after_tolerance_are_keyword_only():
    reads, writes, roles = (), ("amplitude",), ("drive", "readout")
    with pytest.raises(TypeError):
        # The field order before binds_at was removed: mode and fusable would shift.
        TaskSpec("CheckAmplitude", reads, writes, roles, None, None, "prepare", "qubit", False)  # ty: ignore[too-many-positional-arguments]
    spec = TaskSpec("CheckAmplitude", reads, writes, roles, None, None, mode="qubit", fusable=False)
    assert (spec.mode, spec.fusable, spec.tolerance) == ("qubit", False, None)
