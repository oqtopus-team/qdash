"""Regressions for the safety review: holder isolation (B1), leak-free rollback (B2),
quarantine of unmapped ops (B3), inputs invalidated while running (B4), claim validation
(B6), saturation floors (I1), claim immutability (I2), refresh ordering (I3), output
validation (I4), run-parameter identity (I5), future validity (I6), and a differential
check of the engine's fast paths against the reference behavior."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk.wiring import wiring_rows_to_ir
from qdash.workflow.v2.engine import AdmissionError, Engine, OpOutcome, ResourceTracker
from qdash.workflow.v2.model import (
    BARRIER_TASK,
    CHIP_SCOPE,
    HOST_MEMORY,
    Batch,
    Claim,
    Device,
    HardwareProfile,
    ResourceSpec,
    TaskRun,
)
from qdash.workflow.v2.plan import TaskCall, TaskSpec
from qdash.workflow.v2.policy import (
    BatchPolicy,
    Context,
    SerialPolicy,
    StepPolicy,
    WavefrontPolicy,
)
from qdash.workflow.v2.state import ParamStore, ParamStoreView

from ._sim import (
    SimConfig,
    Simulator,
    device_couplings,
    heterogeneous_workload,
    quel3_profile,
    synthetic_device,
)
from .v2_helpers import RandomPolicy, complete, line_device, op, profile

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.workflow.v2.crosstalk import ActiveSet


def engine_for(ops, *, device=None, prof=None, **kwargs) -> Engine:
    engine = Engine(device or line_device(4, mux_size=1), prof or profile(), **kwargs)
    engine.submit(ops)
    return engine


def finish(engine: Engine, batch: Batch, now: float, outputs: dict[Any, Any] | None = None) -> None:
    """Complete ``batch`` of one op, publishing ``outputs``."""
    (only,) = batch.ops
    complete(engine, batch, now, {only.op_id: outputs or {}})


def test_b1_rollback_of_generated_ids_never_releases_a_running_batch():
    a, b, c = op("a", ["0"]), op("b", ["2"]), op("c", ["0"])
    engine = engine_for([a, b, c])
    engine.admit(Batch("b1", (a,)), 0.0)
    view = Context(engine, 0.0)
    tx = view.begin()
    assert tx.add(b)
    assert tx.batches()[0].batch_id != "b1"
    engine.rollback()
    assert engine.can_admit(Batch("probe", (c,)), 0.0).reason == "c: busy:drive:0"
    assert engine.tracker.holders("drive:0")


@pytest.mark.parametrize(
    ("batch_id", "reason"), [("b1", "duplicate_batch"), ("", "empty_batch_id")]
)
def test_b1_probing_with_a_used_or_empty_id_keeps_running_claims(batch_id, reason):
    a, b = op("a", ["0"]), op("b", ["2"])
    engine = engine_for([a, b])
    engine.admit(Batch("b1", (a,)), 0.0)
    held = engine.tracker.holders("drive:0")
    assert engine.can_admit(Batch(batch_id, (b,)), 0.0).reason == reason
    with pytest.raises(AdmissionError, match=reason):
        engine.admit(Batch(batch_id, (b,)), 0.0)
    assert engine.tracker.holders("drive:0") == held
    assert engine.tracker.holders("drive:2") == {}


def test_b1_batch_ids_are_never_reused_after_finishing():
    a, b = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([a, b])
    engine.admit(Batch("b1", (a,)), 0.0)
    finish(engine, Batch("b1", (a,)), 1.0)
    assert engine.can_admit(Batch("b1", (b,)), 1.0).reason == "duplicate_batch"
    assert engine.new_batch_id() != "b1"


def test_b2_mode_mismatch_on_second_op_rolls_back_the_first():
    a, b = op("a", ["0"]), op("b", ["1"], mode="cr")
    engine = engine_for([a, b], prof=profile(max_batch_size=4))
    with pytest.raises(AdmissionError, match="mode_mismatch"):
        engine.admit(Batch("bx", (a, b)), 0.0)
    assert engine.can_admit(Batch("by", (b,), "default"), 0.0).reason == "b: mode_mismatch"
    assert engine.tracker.holders("drive:0") == {}
    assert len(engine.active) == 0


class ExplodingModel:
    provenance = "test"

    def admissible(self, candidate: TaskRun, active: ActiveSet, store: ParamStoreView) -> bool:
        if candidate.op_id == "b":
            raise RuntimeError("model failure")
        return True


def test_b2_crosstalk_exception_leaves_no_claims():
    a, b = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([a, b], prof=profile(max_batch_size=4), crosstalk=ExplodingModel())
    for attempt in (engine.can_admit, engine.admit):
        with pytest.raises(RuntimeError, match="model failure"):
            attempt(Batch("bx", (a, b)), 0.0)
        assert engine.tracker.holders("drive:0") == {}
        assert len(engine.active) == 0

    class AddsBoth:
        def select(self, view: Context) -> tuple[Batch, ...]:
            tx = view.begin()
            tx.add(a)
            tx.add(b)
            return tx.batches()

    with pytest.raises(RuntimeError, match="model failure"):
        engine.dispatch(AddsBoth(), 0.0)
    assert engine.tracker.holders("drive:0") == {}
    assert len(engine.active) == 0


def test_b2_closed_selection_refuses_placements():
    a, b = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([a, b])
    view = Context(engine, 0.0)
    stale = view.begin()
    view.begin()
    with pytest.raises(RuntimeError, match="closed"):
        stale.add(a)
    engine.rollback()
    with pytest.raises(RuntimeError, match="closed"):
        stale.add(b)
    assert engine.tracker.holders("drive:0") == {}


def test_b2_probes_and_rollbacks_never_move_peak():
    ops = [op(str(i), [str(i)]) for i in range(3)]
    prof = profile(max_batch_size=4, memory_mib_per_target=100.0, memory_budget_mib=1000.0)
    engine = engine_for(ops, prof=prof)
    assert engine.can_admit(Batch("p", tuple(ops)), 0.0)
    view = Context(engine, 0.0)
    tx = view.begin()
    for candidate in ops:
        assert tx.add(candidate)
    engine.rollback()
    assert engine.tracker.peak.get(HOST_MEMORY, 0.0) == 0.0
    engine.admit(Batch("real", (ops[0],)), 0.0)
    assert engine.tracker.peak[HOST_MEMORY] == 100.0


def test_b3_unmapped_role_keeps_known_claims_and_respects_quarantine():
    a = op("a", ["0"])
    pump0, pump3 = op("pump0", ["0"], roles=("pump",)), op("pump3", ["3"], roles=("pump",))
    engine = engine_for([a, pump0, pump3])
    claims = engine.device.op_claims(pump0)
    assert Claim("qubit:0") in claims
    assert Claim(CHIP_SCOPE, mode="exclusive:pump0") in claims
    engine.admit(Batch("b1", (a,)), 0.0)
    engine.complete_batch("b1", {}, 1.0, ambiguous=True)
    assert "quarantined" in engine.can_admit(Batch("p0", (pump0,)), 1.0).reason
    assert "quarantined" in engine.can_admit(Batch("p3", (pump3,)), 1.0).reason
    for resource in sorted(engine.tracker.quarantined):
        engine.release_quarantine(resource, 2.0)
    assert engine.can_admit(Batch("p3", (pump3,)), 2.0)


def test_b3_whole_chip_op_ambiguity_quarantines_the_chip():
    pump, other = op("pump", ["0"], roles=("pump",)), op("other", ["3"])
    engine = engine_for([pump, other])
    engine.admit(Batch("b1", (pump,)), 0.0)
    engine.complete_batch("b1", {}, 1.0, ambiguous=True)
    assert CHIP_SCOPE in engine.tracker.quarantined
    assert "quarantined" in engine.can_admit(Batch("b2", (other,)), 1.0).reason


def test_b3_wiring_ir_without_mux_or_role_info_stays_unmapped():
    ir = wiring_rows_to_ir(
        [{"mux": 0, "read_out": "R21B-5", "ctrl": ["Q73A-1"]}, {"mux": 1, "ctrl": ["Q80A-1"]}]
    )
    device = Device.from_wiring_ir(ir, {"0": 0, "4": 1, "9": 7})
    assert device.claims_for("9", "drive") is None
    assert device.claims_for("4", "readout") is None
    assert device.claims_for("4", "drive") == frozenset({Claim("module:ctrl:Q80A")})
    for qid in ("9", "4"):
        assert Claim(CHIP_SCOPE, mode="exclusive:x") in device.op_claims(op("x", [qid]))


@pytest.mark.parametrize(("sites", "roles"), [(("0",), ()), ((), ("drive",))])
def test_b3_ops_need_a_site_and_a_role(sites, roles):
    with pytest.raises(ValueError, match="site and one role"):
        TaskRun("x", "s", "c", "T", sites, roles=roles)


def _invalidate_via_tolerance(store: ParamStore) -> None:
    store.commit(("0", "x"), 9.0, at=0.5, source_op_id="w", tolerance=0.1)


def _invalidate_explicitly(store: ParamStore) -> None:
    store.invalidate(("0", "y"), by="operator")


@pytest.mark.parametrize("invalidate", [_invalidate_via_tolerance, _invalidate_explicitly])
def test_b4_an_input_invalidated_while_running_never_replays_the_reader(invalidate):
    x, y, z = ("0", "x"), ("0", "y"), ("1", "z")
    store = ParamStore()
    store.commit(x, 1.0, at=0.0, source_op_id="w0")
    store.commit(y, 2.0, at=0.0, source_op_id="d", dependency_versions={x: 1})
    reader = op("r", ["1"], reads=[y], writes=[z])
    engine = engine_for([reader], store=store)
    batch = Batch("b", (reader,))
    engine.admit(batch, 0.0)
    invalidate(store)
    assert store.version(y) == 1
    finish(engine, batch, 1.0, {z: 3.0})
    # Measured and persisted: it stands, and the change is noted, not replayed.
    assert engine.status("r") == "succeeded"
    assert store.value(z) == 3.0
    assert [e.op_ids for e in engine.events.of_kind("stale_inputs")] == [("r",)]
    assert [e.op_ids for e in engine.events.of_kind("admit")] == [("r",)]


def test_b4_a_concurrent_writer_never_replays_a_running_reader():
    x, y, z = ("0", "x"), ("0", "y"), ("1", "z")
    store = ParamStore()
    store.commit(x, 1.0, at=0.0, source_op_id="w0")
    store.commit(y, 2.0, at=0.0, source_op_id="d", dependency_versions={x: 1})
    writer = op("w", ["2"], writes=[x], tolerance=0.1)
    reader = op("r", ["1"], reads=[y], writes=[z])
    engine = engine_for([writer, reader], store=store)
    engine.admit(Batch("bw", (writer,)), 0.0)
    engine.admit(Batch("br", (reader,)), 0.0)
    finish(engine, Batch("bw", (writer,)), 1.0, {x: 5.0})
    invalidated = store.current(y)
    assert invalidated is not None and invalidated.invalidated_by == "w"
    finish(engine, Batch("br", (reader,)), 2.0, {z: 3.0})
    assert engine.status("r") == "succeeded"
    assert engine.events.of_kind("stale_inputs")[0].op_ids == ("r",)


@pytest.mark.parametrize("amount", [-1.0, math.nan, math.inf])
def test_b6_claim_amounts_must_be_finite_and_nonnegative(amount):
    with pytest.raises(ValueError, match="finite amount"):
        Claim("r", amount)
    assert Claim("r", 0.0).amount == 0.0


@pytest.mark.parametrize(
    ("kind", "capacity"), [("budget", math.nan), ("budget", math.inf), ("budget", -1.0)]
)
def test_b6_capacities_must_be_finite_and_positive(kind, capacity):
    with pytest.raises(ValueError, match="capacity"):
        ResourceSpec("r", kind, capacity)


def test_b6_count_claims_must_be_integral():
    tracker = ResourceTracker({"slots": ResourceSpec("slots", "count", 2)})
    with pytest.raises(ValueError, match="integral"):
        tracker.check("h", [Claim("slots", 1.5)])


@pytest.mark.parametrize(
    "overrides",
    [
        {"memory_mib_per_target": -1.0},
        {"memory_budget_mib": math.inf},
        {"memory_budget_mib": 0.0},
        {"default_acquire_s": math.nan},
        {"stage_fixed_s": {"prepare": -1.0}},
        {"max_acquire_targets": 0},
    ],
)
def test_b6_profiles_reject_invalid_costs(overrides):
    with pytest.raises(ValueError, match="must"):
        profile(**overrides)


class PerTaskMemory(HardwareProfile):
    """Charges 150 MiB for unknown tasks but only 10 MiB for ``Small``."""

    @override
    def host_claims(self, op: TaskRun) -> tuple[Claim, ...]:
        return (Claim(HOST_MEMORY, 10.0 if op.task_name == "Small" else 150.0),)


def test_i1_custom_host_costs_disable_the_saturation_shortcut():
    prof = PerTaskMemory("custom", memory_budget_mib=200.0, max_batch_size=1)
    assert prof.min_host_claims() is None
    big, small = op("big", ["0"], task="Big"), op("small", ["1"], task="Small")
    engine = engine_for([big, small], prof=prof)
    assert engine.host_floor == ()
    engine.admit(Batch("b1", (big,)), 0.0)
    admitted = engine.dispatch(BatchPolicy(), 0.0)
    assert [b.op_ids for b in admitted] == [("small",)]
    floor = quel3_profile().min_host_claims()
    assert floor is not None
    assert {c.resource for c in floor} >= {HOST_MEMORY}


def test_i2_claims_are_fixed_at_submit():
    class Tunable(HardwareProfile):
        @override
        def host_claims(self, op: TaskRun) -> tuple[Claim, ...]:
            return (Claim(HOST_MEMORY, self.memory_mib_per_target),)

    prof = Tunable("t", memory_mib_per_target=50.0, memory_budget_mib=100.0)
    a = op("a", ["0"])
    engine = engine_for([a], prof=prof)
    object.__setattr__(prof, "memory_mib_per_target", 500.0)
    engine.admit(Batch("b1", (a,)), 0.0)
    assert engine.tracker.used(HOST_MEMORY) == 50.0


def test_i2_wakeup_clears_every_waiter_entry_of_an_op():
    device = line_device(
        4,
        mux_size=1,
        extra={"awg": ResourceSpec("awg", "count", 2)},
        drive_extra={str(i): [Claim("awg")] for i in range(4)},
    )
    ops = [op(str(i), [str(i)]) for i in range(3)]
    engine = engine_for(ops, device=device)
    engine.admit(Batch("b0", (ops[0],)), 0.0)
    engine.admit(Batch("b1", (ops[1],)), 0.0)
    assert not engine.can_admit(Batch("b2", (ops[2],)), 0.0)
    assert engine.is_memo_blocked("2")
    engine.complete_batch("b0", {"0": OpOutcome("succeeded")}, 1.0)
    assert not engine.is_memo_blocked("2")
    assert not any("2" in waiting for waiting in engine._waiters.values())
    assert engine.can_admit(Batch("b3", (ops[2],)), 1.0)


def test_i3_refresh_writer_does_not_wait_for_the_stale_reader():
    k = ("0", "k")
    writer = op("w", ["0"], writes=[k], validity_ttl_s=5.0)
    filler = op("f", ["1"], task="Long", writes=[("1", "f")])
    reader = op("r", ["2"], reads=[k], writes=[("2", "r")])
    prof = profile(acquire_s_by_task={"Long": 10.0})
    sim = Simulator(line_device(4, mux_size=1), prof, SerialPolicy())
    metrics = sim.run([writer, filler, reader])
    assert metrics.refresh_rounds == 1
    assert metrics.status_counts == {"succeeded": 4}
    assert metrics.t_ready_s is not None
    reader_state = sim.engine.state("r")
    assert reader_state is not None
    assert "w~r1" in reader_state.preds


def test_i3_refresh_keeps_waiting_for_a_reader_it_depends_on():
    k, u = ("0", "k"), ("2", "u")
    writer = op("w", ["0"], writes=[k], reads=[u])
    reader = op("r", ["2"], reads=[k], writes=[u])
    engine = engine_for([writer])
    engine.submit([reader])
    engine.admit(Batch("b1", (writer,)), 0.0)
    finish(engine, Batch("b1", (writer,)), 1.0, {k: 1.0})
    upstream = op("u", ["3"], writes=[u])
    refresh = replace(writer, op_id="w~r1")
    engine.submit([upstream, refresh], 2.0, refresh=True)
    state = engine.state("w~r1")
    assert state is not None
    assert "r" in state.preds
    assert engine.status("r") == "ready"


@pytest.mark.parametrize(
    "bad", [{("0", "other"): 1.0}, {}, {("0", "x"): 1.0}], ids=["undeclared", "none", "partial"]
)
def test_i4_invalid_outputs_fail_the_op_and_release_its_claims(bad):
    a = op("a", ["0"], writes=[("0", "x"), ("0", "y")])
    engine = engine_for([a])
    engine.admit(Batch("b", (a,)), 0.0)
    finish(engine, Batch("b", (a,)), 1.0, bad)
    assert engine.status("a") == "failed"
    assert "outputs do not match the plan" in engine.failure_reason("a")
    assert engine.tracker.holder_count == 0
    assert engine.store.keys() == ()


def test_i5_run_params_are_identity_and_block_fusion():
    coarse = op("a", ["0"], run_params={"detuning": 1.0})
    fine = op("b", ["1"], run_params={"detuning": 0.1})
    assert coarse != replace(coarse, run_params={"detuning": 2.0})
    assert hash(coarse) == hash(replace(coarse, run_params={"detuning": 1.0}))
    engine = engine_for([coarse, fine], prof=profile(max_batch_size=4))
    assert engine.can_admit(Batch("x", (coarse, fine)), 0.0).reason == "b: incompatible"
    admitted = engine.dispatch(BatchPolicy(), 0.0)
    assert sorted(b.op_ids for b in admitted) == [("a",), ("b",)]


def test_i5_only_the_submitted_op_is_admitted():
    a = op("a", ["0"], run_params={"amplitude": 0.1})
    engine = engine_for([a])
    impostor = replace(a, run_params={"amplitude": 0.9})
    assert engine.can_admit(Batch("x", (impostor,)), 0.0).reason == "a: mismatch"
    moved = replace(a, sites=("3",))
    assert engine.can_admit(Batch("x", (moved,)), 0.0).reason == "a: mismatch"
    assert engine.can_admit(Batch("x", (replace(a),)), 0.0)


def test_i6_inputs_must_already_be_valid():
    k = ("0", "x")
    store = ParamStore()
    store.commit(k, 1.0, at=5.0, source_op_id="w")
    reader = op("r", ["1"], reads=[k])
    engine = engine_for([reader], store=store)
    assert engine.can_admit(Batch("b", (reader,)), 0.0).reason == "r: future_input"
    assert engine.can_admit(Batch("b", (reader,)), 6.0)


def test_policies_get_a_read_only_store():
    engine = engine_for([op("a", ["0"])])
    view = Context(engine, 3.0)
    assert isinstance(view.store, ParamStoreView)
    assert view.store.at == 3.0
    assert not hasattr(view.store, "commit")
    assert not hasattr(view.store, "invalidate")


def _differential_ops(seed: int) -> list[TaskRun]:
    rng = np.random.default_rng(seed)
    device = synthetic_device(32)
    couplings = device_couplings(device)
    keys = [(str(q), name) for q in range(32) for name in ("a", "b")]
    ops = []
    for i in range(60):
        if rng.random() < 0.25:
            site = "-".join(couplings[int(rng.integers(len(couplings)))])
        else:
            site = str(int(rng.integers(32)))
        reads = {keys[j] for j in rng.choice(len(keys), size=int(rng.integers(0, 3)))}
        writes = {keys[j] for j in rng.choice(len(keys), size=int(rng.integers(1, 3)))}
        ops.append(
            op(
                f"op{i}",
                [site],
                reads=reads,
                writes=writes,
                task=f"T{int(rng.integers(2))}",
                mode=("default", "cr")[int(rng.integers(2))],
                tolerance=0.05,
                validity_ttl_s=None if rng.random() < 0.5 else 40.0,
            )
        )
    return ops


@pytest.mark.parametrize("seed", range(30))
def test_fast_paths_match_the_reference_engine(seed):
    device = synthetic_device(32)
    prof = replace(quel3_profile(), memory_budget_mib=600.0, max_acquire_targets=6)
    config = SimConfig(
        seed=seed,
        duration_noise=0.3,
        ambiguous_fault_prob=0.02,
        drift_invalidate_prob=0.3,
        max_attempts=4,
    )
    ops = _differential_ops(seed)
    policies: list[Any] = [
        WavefrontPolicy,
        BatchPolicy,
        StepPolicy,
        lambda: RandomPolicy(seed),
    ]
    for make_policy in policies:
        runs = [
            Simulator(device, prof, make_policy(), config=config, fast_paths=fast).run(ops)
            for fast in (True, False)
        ]
        fast, reference = runs
        assert fast.event_digest == reference.event_digest
        assert fast.final_values == reference.final_values
        assert fast.status_counts == reference.status_counts


def test_r1_empty_mux_wiring_runs_alone_and_quarantines_the_chip():
    ir = wiring_rows_to_ir([{"mux": 0, "read_out": "R21B-5", "ctrl": ["Q73A-1"]}, {"mux": 1}])
    device = Device.from_wiring_ir(ir, {"0": 0, "4": 1})
    assert device.claims_for("mux:1", "drive") is None
    assert device.claims_for("4", "drive") is None
    mux_op, qubit_op = op("m", ["mux:1"]), op("q", ["0"])
    assert Claim(CHIP_SCOPE, mode="exclusive:m") in device.op_claims(mux_op)
    engine = engine_for([mux_op, qubit_op], device=device)
    engine.admit(Batch("b1", (mux_op,)), 0.0)
    assert not engine.can_admit(Batch("b2", (qubit_op,)), 0.0)
    engine.complete_batch("b1", {}, 1.0, ambiguous=True)
    assert CHIP_SCOPE in engine.tracker.quarantined
    assert "quarantined" in engine.can_admit(Batch("b3", (qubit_op,)), 1.0).reason


def test_r1_explicitly_empty_wiring_entry_is_unmapped():
    device = Device("d", {}, {("0", "drive"): frozenset(), ("0", "readout"): frozenset()})
    assert device.claims_for("0", "drive") is None
    assert Claim(CHIP_SCOPE, mode="exclusive:a") in device.op_claims(op("a", ["0"]))


class FlakyEstimate(HardwareProfile):
    @override
    def estimate_hardware_duration(self, batch: Batch | Sequence[TaskRun]) -> float:
        if self.name == "broken":
            raise RuntimeError("estimate failed")
        return super().estimate_hardware_duration(batch)


def test_r2_failing_estimate_leaves_no_admitted_state():
    prof = FlakyEstimate("broken", memory_mib_per_target=10.0, memory_budget_mib=100.0)
    a = op("a", ["0"])
    engine = engine_for([a], prof=prof)
    with pytest.raises(RuntimeError, match="estimate failed"):
        engine.admit(Batch("b1", (a,)), 0.0)
    assert engine.tracker.holder_count == 0
    assert engine.tracker.peak == {}
    assert engine.in_flight == 0
    assert engine.hardware_in_flight == 0
    assert len(engine.active) == 0
    assert engine.status("a") == "ready"
    object.__setattr__(prof, "name", "fixed")
    engine.admit(Batch("b1", (a,)), 0.0)
    assert engine.status("a") == "running"


def test_r3_refresh_keeps_read_after_write_on_an_unstarted_reader():
    x, y = ("0", "x"), ("1", "y")
    writer = op("w", ["0"], reads=[y], writes=[x])
    reader = op("r", ["1"], reads=[x], writes=[y])
    engine = engine_for([writer, reader])
    engine.admit(Batch("bw", (writer,)), 0.0)
    finish(engine, Batch("bw", (writer,)), 1.0, {x: 1.0})
    assert engine.status("r") == "ready"
    engine.submit([replace(writer, op_id="w~r1")], 2.0, refresh=True)
    refreshed = engine.state("w~r1")
    assert refreshed is not None
    assert "r" in refreshed.preds
    assert engine.status("w~r1") == "pending"
    engine.admit(Batch("br", (reader,)), 2.0)
    finish(engine, Batch("br", (reader,)), 3.0, {y: 7.0})
    assert engine.status("r") == "succeeded"
    engine.admit(Batch("bw2", (refreshed.op,)), 4.0)
    assert engine.bound_inputs("w~r1") == {y: 7.0}


def test_r4_nested_run_params_are_frozen():
    params: dict[str, Any] = {"sweep": {"points": [1, 2]}, "tags": {"a"}}
    frozen = op("a", ["0"], run_params=params)
    key = frozen.run_key
    params["sweep"]["points"].append(3)
    assert frozen.run_params["sweep"]["points"] == (1, 2)
    assert frozen.run_params["tags"] == frozenset({"a"})
    assert frozen.run_key == key
    with pytest.raises(TypeError):
        frozen.run_params["sweep"]["points"] = ()
    assert frozen == op("a", ["0"], run_params={"tags": {"a"}, "sweep": {"points": (1, 2)}})


def test_r5_refresh_covers_inputs_expiring_during_acquisition():
    k = ("0", "k")
    writer = op("w", ["0"], writes=[k], validity_ttl_s=5.0)
    filler = op("f", ["1"], task="Long", writes=[("1", "f")])
    reader = op("r", ["2"], reads=[k], writes=[("2", "r")])
    prof = profile(acquire_s_by_task={"Long": 3.0})
    sim = Simulator(
        line_device(4, mux_size=1), prof, SerialPolicy(), config=SimConfig(duration_noise=0.0)
    )
    metrics = sim.run([writer, filler, reader])
    assert metrics.status_counts == {"succeeded": 4}
    assert metrics.refresh_rounds == 1
    assert metrics.t_ready_s is not None


def test_r5_refresh_does_not_inherit_a_barrier_waiting_on_the_stale_reader():
    k = ("0", "k")
    ops = [
        op("w", ["0"], writes=[k], validity_ttl_s=5.0),
        op("f", ["1"], task="Long", writes=[("1", "f")]),
        op("r", ["2"], reads=[k], writes=[("2", "r")]),
        op("fence", [], task=BARRIER_TASK, roles=()),
        op("z", ["3"], writes=[("3", "z")]),
    ]
    sim = Simulator(
        line_device(4, mux_size=1), profile(acquire_s_by_task={"Long": 10.0}), SerialPolicy()
    )
    metrics = sim.run(ops)
    # Batches hold the hardware through their analysis, so the 5 s value expires again
    # before the run ends and later rounds refresh it too; every op still succeeds.
    assert set(metrics.status_counts) == {"succeeded"} and metrics.t_ready_s is not None
    fence = sim.engine.state("fence")
    assert fence is not None
    assert "w~r1" in fence.preds


def test_r6_store_values_cannot_be_mutated_in_place():
    key = ("0", "iq")
    payload: dict[str, Any] = {"points": [1, 2], "meta": {"unit": "GHz"}}
    store = ParamStore()
    store.commit(key, payload, at=0.0, source_op_id="w")
    payload["points"].append(3)
    record = store.view(1.0).valid_record(key)
    assert record is not None
    assert record.value["points"] == (1, 2)
    with pytest.raises(TypeError):
        record.value["meta"]["unit"] = "MHz"
    reader = op("r", ["1"], reads=[key])
    engine = engine_for([reader], store=store)
    engine.admit(Batch("b", (reader,)), 1.0)
    bound = engine.bound_inputs("r")[key]
    with pytest.raises(TypeError):
        bound["points"] = ()
    assert store.version(key) == 1


class RefusesBad(HardwareProfile):
    @override
    def host_claims(self, op: TaskRun) -> tuple[Claim, ...]:
        if op.op_id == "bad":
            raise RuntimeError("no cost model")
        return ()


def test_r7_failed_submission_changes_nothing():
    k = ("0", "k")
    good, bad = op("good", ["1"]), op("bad", ["0"], writes=[k])
    engine = Engine(line_device(4), RefusesBad("p"))
    with pytest.raises(RuntimeError, match="no cost model"):
        engine.submit([good, bad])
    assert engine.ops() == ()
    reader = op("reader", ["2"], reads=[k])
    engine.submit([good, reader])
    state = engine.state("reader")
    assert state is not None
    assert state.preds == frozenset()
    assert engine.status("reader") == "ready"
    with pytest.raises(ValueError, match="already submitted"):
        engine.submit([op("x", ["3"]), op("x", ["3"])])
    assert engine.state("x") is None


def test_r8_profile_cost_maps_are_frozen_copies():
    fixed = {"prepare": 1.0}
    prof = profile(stage_fixed_s=fixed)
    fixed["prepare"] = 100.0
    assert prof.stage_fixed_s["prepare"] == 1.0
    with pytest.raises(TypeError):
        prof.acquire_s_by_task["x"] = 1.0  # ty: ignore[invalid-assignment]


@pytest.mark.parametrize("ttl", [math.nan, math.inf, -1.0, 0.0])
def test_r8_ttls_must_be_finite_and_positive(ttl):
    with pytest.raises(ValueError, match="TTL"):
        TaskSpec("T", default_ttl_s=ttl)
    with pytest.raises(ValueError, match="TTL"):
        TaskCall("T", ttl_s=ttl)
    with pytest.raises(ValueError, match="TTL"):
        op("a", ["0"], validity_ttl_s=ttl)
    with pytest.raises(ValueError, match="TTL"):
        ParamStore().commit(("0", "x"), 1.0, at=0.0, source_op_id="w", ttl_s=ttl)


@pytest.mark.parametrize("policy", [WavefrontPolicy, BatchPolicy, StepPolicy])
def test_feasible_workload_completes_in_both_engine_modes(policy):
    device = synthetic_device(32)
    plan = heterogeneous_workload(device, ttl_s=None)
    digests = set()
    for fast in (True, False):
        sim = Simulator(device, quel3_profile(), policy(), fast_paths=fast)
        metrics = sim.run(plan.ops, plan.writes)
        assert metrics.status_counts == {"succeeded": len(plan.ops)}
        assert metrics.t_ready_s is not None
        assert metrics.valid_fraction == 1.0
        assert sim.engine.tracker.holder_count == 0
        assert len(sim.engine.active) == 0
        assert sim.engine.in_flight == 0
        digests.add(metrics.event_digest)
    assert len(digests) == 1


def test_r5_refresh_unblocks_a_read_modify_write_op():
    x = ("0", "x")
    ops = [
        op("a", ["0"], writes=[x], validity_ttl_s=5.0),
        op("f", ["1"], task="Long", writes=[("1", "f")]),
        op("b", ["2"], reads=[x], writes=[x]),
    ]
    sim = Simulator(
        line_device(4, mux_size=1), profile(acquire_s_by_task={"Long": 10.0}), SerialPolicy()
    )
    metrics = sim.run(ops)
    assert metrics.status_counts == {"succeeded": 4}
    assert metrics.refresh_rounds == 1
    assert metrics.t_ready_s is not None
    refreshed, rewriter = sim.engine.state("a~r1"), sim.engine.state("b")
    assert refreshed is not None
    assert rewriter is not None
    assert "b" not in refreshed.preds
    assert "a~r1" in rewriter.preds
    assert sim.engine.writer_op(x) == rewriter.op


def test_r5_refresh_still_waits_for_a_rewriter_it_reads_from():
    x, y = ("0", "x"), ("1", "y")
    writer = op("a", ["0"], reads=[y], writes=[x])
    rewriter = op("b", ["1"], reads=[x], writes=[x, y])
    engine = engine_for([writer, rewriter])
    engine.submit([replace(writer, op_id="a~r1")], 1.0, refresh=True)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert "b" in refreshed.preds


def test_r5_blind_overwrite_is_never_deferred():
    x = ("0", "x")
    engine = engine_for([op("a", ["0"], writes=[x]), op("b", ["1"], writes=[x])])
    engine.submit([op("a~r1", ["0"], writes=[x])], 1.0, refresh=True)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert "b" in refreshed.preds


def test_r4_numpy_run_params_are_read_only_copies():
    source = np.array([1, 2])
    first = op("a", ["0"], run_params={"amplitudes": source})
    source[0] = 99
    frozen = first.run_params["amplitudes"]
    assert frozen.tolist() == [1, 2]
    with pytest.raises(ValueError, match="read-only"):
        frozen[0] = 5
    assert first == op("a", ["0"], run_params={"amplitudes": np.array([1, 2])})
    assert first != op("a", ["0"], run_params={"amplitudes": np.array([1, 3])})
    assert first != op("a", ["0"], run_params={"amplitudes": np.array([1.0, 2.0])})
    assert '"__ndarray__"' in first.run_key


class Box:
    def __init__(self) -> None:
        self.items: list[int] = []


@pytest.mark.parametrize("value", [Box(), np.array([Box()], dtype=object)])
def test_r4_r6_mutable_objects_are_refused(value):
    with pytest.raises(TypeError):
        op("a", ["0"], run_params={"v": value})
    with pytest.raises(TypeError):
        ParamStore().commit(("0", "x"), value, at=0.0, source_op_id="w")


def test_r6_numpy_store_values_are_read_only():
    key = ("0", "trace")
    source = np.array([1])
    store = ParamStore()
    store.commit(key, {"trace": source, "raw": bytearray(b"ab")}, at=0.0, source_op_id="w")
    source[0] = 7
    record = store.view(1.0).valid_record(key)
    assert record is not None
    assert record.value["trace"].tolist() == [1]
    assert record.value["raw"] == b"ab"
    with pytest.raises(ValueError, match="read-only"):
        record.value["trace"][0] = 3
    _, hit = store.commit(
        key, {"trace": np.array([1]), "raw": b"ab"}, at=2.0, source_op_id="w2", tolerance=0.0
    )
    assert hit == ()


def test_r5_refresh_defers_a_whole_chain_of_rewriters():
    x = ("0", "x")
    a = op("a", ["0"], writes=[x], validity_ttl_s=5.0)
    b = op("b", ["1"], reads=[x], writes=[x])
    c = op("c", ["2"], reads=[x], writes=[x])
    engine = engine_for([a, b, c])
    engine.admit(Batch("ba", (a,)), 0.0)
    finish(engine, Batch("ba", (a,)), 1.0, {x: 1.0})
    engine.submit([replace(a, op_id="a~r1")], 20.0, refresh=True)
    refreshed, first, second = (engine.state(i) for i in ("a~r1", "b", "c"))
    assert refreshed is not None and first is not None and second is not None
    assert {"b", "c"}.isdisjoint(refreshed.preds)
    assert "a~r1" in first.preds
    assert "b" in second.preds
    assert engine.status("b") == "pending"
    assert engine.writer_op(x) == c
    assert engine._deps.writers(x) == ("a", "a~r1", "b", "c")


def test_r5_chain_with_a_blind_overwrite_is_not_deferred():
    x = ("0", "x")
    a = op("a", ["0"], writes=[x])
    blind = op("b", ["1"], writes=[x])
    c = op("c", ["2"], reads=[x], writes=[x])
    engine = engine_for([a, blind, c])
    engine.submit([replace(a, op_id="a~r1")], 1.0, refresh=True)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert "c" in refreshed.preds
    assert engine.writer_op(x) == refreshed.op


def test_r5_chain_feeding_the_refresh_is_not_deferred():
    x, y = ("0", "x"), ("1", "y")
    a = op("a", ["0"], reads=[y], writes=[x])
    b = op("b", ["1"], reads=[x], writes=[x, y])
    c = op("c", ["2"], reads=[x], writes=[x])
    engine = engine_for([a, b, c])
    engine.submit([replace(a, op_id="a~r1")], 1.0, refresh=True)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert {"b", "c"} <= refreshed.preds


def test_r5_chain_refresh_runs_to_completion():
    x = ("0", "x")
    ops = [
        op("a", ["0"], writes=[x], validity_ttl_s=5.0),
        op("f", ["1"], task="Long", writes=[("1", "f")]),
        op("b", ["2"], reads=[x, ("1", "f")], writes=[x]),
        op("c", ["3"], reads=[x], writes=[x]),
    ]
    sim = Simulator(
        line_device(4, mux_size=1),
        profile(acquire_s_by_task={"Long": 10.0}),
        BatchPolicy(),
        value_fn=lambda op_, key, inputs, previous, rng: op_.op_id,
    )
    metrics = sim.run(ops)
    assert metrics.status_counts == {"succeeded": 5}
    assert metrics.refresh_rounds == 1
    assert metrics.final_values[x] == "c"
    commits = [e.op_ids[0] for e in sim.engine.events.of_kind("succeeded")]
    assert commits.index("a~r1") < commits.index("b") < commits.index("c")


def test_r4_frozen_arrays_cannot_be_made_writable():
    frozen = op("a", ["0"], run_params={"v": np.arange(6).reshape(2, 3).T}).run_params["v"]
    assert frozen.tolist() == [[0, 3], [1, 4], [2, 5]]
    with pytest.raises(ValueError, match="WRITEABLE"):
        frozen.setflags(write=True)
    store = ParamStore()
    store.commit(("0", "x"), np.array([1.0]), at=0.0, source_op_id="w")
    with pytest.raises(ValueError, match="WRITEABLE"):
        store.value(("0", "x")).setflags(write=True)


def test_r4_structured_arrays_with_objects_are_refused():
    value = np.array([(1, Box())], dtype=[("n", "i4"), ("box", "O")])
    with pytest.raises(TypeError, match="Python objects"):
        op("a", ["0"], run_params={"v": value})
    with pytest.raises(TypeError, match="Python objects"):
        ParamStore().commit(("0", "x"), value, at=0.0, source_op_id="w")
    plain = np.array([(1, 2.0)], dtype=[("n", "i4"), ("f", "f8")])
    assert op("b", ["0"], run_params={"v": plain}).run_params["v"].tolist() == [(1, 2.0)]
