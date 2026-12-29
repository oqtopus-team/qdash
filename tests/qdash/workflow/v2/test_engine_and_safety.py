"""Admission engine: resource kinds, memory backpressure, phases, quarantine, stalls,
and randomized conflict-serializability against a serial run."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from qdash.workflow.v2.engine import (
    AdmissionError,
    Engine,
    PolicyStallError,
    ResourceTracker,
)
from qdash.workflow.v2.model import Batch, Claim, ResourceSpec, TaskRun
from qdash.workflow.v2.policy import BatchPolicy, Context, SerialPolicy
from qdash.workflow.v2.sim import SimConfig, Simulator
from qdash.workflow.v2.state import ParamStore

from .v2_helpers import (
    NothingPolicy,
    RandomPolicy,
    hashed_value,
    line_device,
    op,
    profile,
)


def engine_for(ops, *, device=None, prof=None, **kwargs) -> Engine:
    engine = Engine(device or line_device(4), prof or profile(), **kwargs)
    engine.submit(ops)
    return engine


def test_tracker_kinds_and_atomic_acquire():
    tracker = ResourceTracker(
        {
            "x": ResourceSpec("x"),
            "slots": ResourceSpec("slots", "count", 2),
            "mem": ResourceSpec("mem", "budget", 100.0),
            "lo": ResourceSpec("lo", "mode"),
        }
    )
    tracker.acquire("a", [Claim("x"), Claim("slots"), Claim("mem", 60.0), Claim("lo", mode="q")])
    assert tracker.check("b", [Claim("x")]) == "busy:x"
    assert tracker.check("a", [Claim("x")]) is None
    assert tracker.check("b", [Claim("mem", 50.0)]) == "capacity:mem"
    assert tracker.check("b", [Claim("lo", mode="cr")]) == "mode:lo"
    assert tracker.check("b", [Claim("lo", mode="q"), Claim("slots")]) is None
    with pytest.raises(AdmissionError):
        tracker.acquire("b", [Claim("slots"), Claim("mem", 50.0)])
    assert tracker.used("slots") == 1.0
    tracker.acquire("b", [Claim("slots"), Claim("lo", mode="q")])
    assert tracker.check("c", [Claim("slots")]) == "capacity:slots"
    tracker.note_peak("a")
    assert tracker.release("a") == {"x": 1.0, "slots": 1.0, "mem": 60.0, "lo": 0.0}
    assert tracker.mode("lo") == "q"
    tracker.release("b")
    assert tracker.mode("lo") is None
    assert tracker.used("slots") == 0.0
    assert tracker.peak["mem"] == 60.0


def test_exclusive_readout_shared_only_inside_one_batch():
    a, b = op("a", ["0"]), op("b", ["1"])
    serial_profile = engine_for([a, b])
    serial_profile.admit(Batch("b1", (a,)), 0.0)
    assert serial_profile.can_admit(Batch("b2", (b,)), 0.0).reason == "b: busy:ro:0"
    fused = engine_for([a, b], prof=profile(max_batch_size=4))
    fused.admit(Batch("b1", (a, b)), 0.0)
    assert fused.hardware_in_flight == 1


def test_count_resource_limits_concurrent_ops():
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
    assert engine.can_admit(Batch("b2", (ops[2],)), 0.0).reason == "2: capacity:awg"


def test_mode_resource_requires_agreement():
    device = line_device(
        4,
        mux_size=1,
        extra={"lo": ResourceSpec("lo", "mode")},
        drive_extra={str(i): [Claim("lo")] for i in range(4)},
    )
    qubit_band = [op("a", ["0"]), op("b", ["1"])]
    cr_band = op("c", ["2"], mode="cr")
    engine = engine_for([*qubit_band, cr_band], device=device)
    engine.admit(Batch("ba", (qubit_band[0],)), 0.0)
    assert engine.can_admit(Batch("bb", (qubit_band[1],)), 0.0)
    assert engine.can_admit(Batch("bc", (cr_band,), "cr"), 0.0).reason == "c: mode:lo"
    assert engine.can_admit(Batch("bx", (cr_band,), "default"), 0.0).reason == "c: mode_mismatch"


def test_rejected_batch_leaves_no_partial_claims():
    a, b = op("a", ["0"]), op("b", ["0"])
    engine = engine_for([a, b], prof=profile(max_batch_size=4))
    with pytest.raises(AdmissionError, match="same_qubit"):
        engine.admit(Batch("b1", (a, b)), 0.0)
    assert len(engine.active) == 0
    assert engine.tracker.holders("drive:0") == {}
    assert engine.events.of_kind("reject")[0].batch_id == "b1"


def test_memory_budget_backpressure_never_exceeds_host_budget():
    device = line_device(16, mux_size=1)
    prof = profile(
        max_batch_size=16,
        memory_mib_per_target=120.0,
        memory_budget_mib=500.0,
    )
    ops = [op(str(i), [str(i)], writes=[(str(i), "x")]) for i in range(16)]
    sim = Simulator(device, prof, BatchPolicy())
    metrics = sim.run(ops)
    assert metrics.status_counts == {"committed": 16}
    assert metrics.peak_memory_mib == pytest.approx(480.0)
    admitted = sim.engine.events.of_kind("admit")
    assert max(len(e.op_ids) for e in admitted) == 4
    assert len(admitted) == 4


def test_hardware_is_released_before_analysis_finishes():
    first, second = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([first, second], prof=profile(analysis_workers=1))
    engine.admit(Batch("b1", (first,)), 0.0)
    assert not engine.can_admit(Batch("b2", (second,)), 1.0)
    engine.finish_hardware("b1", 2.0)
    assert engine.start_analyses(2.0) == [first]
    assert engine.status("a") == "analyzing"
    engine.admit(Batch("b2", (second,)), 2.0)
    engine.finish_hardware("b2", 4.0)
    assert engine.start_analyses(4.0) == []
    engine.finish_analyze("a", 5.0)
    assert engine.start_analyses(5.0) == [second]
    assert engine.commit("a", 5.0)
    assert engine.busy_s["ro:0"] == pytest.approx(4.0)


def test_ambiguous_failure_quarantines_and_never_replays():
    a, b, c = op("a", ["0"]), op("b", ["1"]), op("c", ["2"])
    engine = engine_for([a, b, c])
    engine.admit(Batch("b1", (a,)), 0.0)
    engine.finish_hardware("b1", 1.0, ambiguous=True)
    assert engine.status("a") == "ambiguous"
    assert {"drive:0", "ro:0", "qubit:0"} <= engine.tracker.quarantined
    assert "chip:scope" not in engine.tracker.quarantined
    assert "quarantined:ro:0" in engine.can_admit(Batch("bb", (b,)), 1.0).reason
    assert engine.can_admit(Batch("bc", (c,)), 1.0)
    assert engine.dispatch(SerialPolicy(), 1.0)[0].op_ids == ("c",)
    assert [e.op_ids for e in engine.events.of_kind("admit")].count(("a",)) == 1
    engine.release_quarantine("ro:0", 2.0)
    assert engine.can_admit(Batch("bb2", (b,)), 2.0)


def test_simulated_ambiguous_faults_are_never_replayed():
    device = line_device(8, mux_size=1)
    ops = [op(str(i), [str(i)], writes=[(str(i), "x")]) for i in range(8)]
    sim = Simulator(
        device, profile(), BatchPolicy(), config=SimConfig(ambiguous_fault_prob=0.3, seed=3)
    )
    metrics = sim.run(ops)
    ambiguous = metrics.status_counts.get("ambiguous", 0)
    assert ambiguous > 0
    assert metrics.quarantined
    for event in sim.engine.events.of_kind("ambiguous"):
        admits = [e for e in sim.engine.events.of_kind("admit") if event.op_ids[0] in e.op_ids]
        assert len(admits) == 1


def test_failure_stops_or_continues_dependents():
    k = ("0", "x")
    stop = [op("w", ["0"], writes=[k]), op("r", ["1"], reads=[k]), op("rr", ["2"], reads=[k])]
    engine = engine_for(stop)
    engine.admit(Batch("b", (stop[0],)), 0.0)
    engine.finish_hardware("b", 1.0, failed=["w"])
    assert [engine.status(i) for i in ("w", "r", "rr")] == ["failed", "blocked", "blocked"]
    go_on = [op("w", ["0"], writes=[k], on_failure="continue"), op("r", ["1"], reads=[k])]
    engine = engine_for(go_on)
    engine.admit(Batch("b", (go_on[0],)), 0.0)
    engine.finish_hardware("b", 1.0, failed=["w"])
    assert engine.status("r") == "ready"


def test_adaptive_retry_requeues_until_max_attempts():
    a = op("a", ["0"])
    engine = engine_for([a], max_attempts=2)
    for attempt in (1, 2):
        engine.admit(Batch(f"b{attempt}", (a,)), float(attempt))
        engine.finish_hardware(f"b{attempt}", float(attempt))
        engine.start_analyses(float(attempt))
        engine.finish_analyze("a", float(attempt), outcome="retry")
    assert engine.status("a") == "failed"
    assert len(engine.events.of_kind("retry")) == 1


def test_commit_rechecks_bound_input_versions():
    k = ("0", "x")
    reader = op("r", ["1"], reads=[k], writes=[("1", "y")])
    engine = engine_for([reader])
    engine.admit(Batch("b", (reader,)), 0.0)
    engine.store.commit(k, 1.0, at=0.5, source_op_id="external")
    engine.finish_hardware("b", 1.0)
    engine.start_analyses(1.0)
    engine.finish_analyze("r", 1.0, outputs={("1", "y"): 2.0})
    assert not engine.commit("r", 1.0)
    assert engine.status("r") == "ready"
    assert engine.events.of_kind("stale_commit")


def test_inputs_must_stay_valid_through_acquisition():
    k = ("0", "x")
    reader = op("r", ["1"], reads=[k])
    store = ParamStore()
    store.commit(k, 1.0, at=0.0, source_op_id="w", ttl_s=1.5)
    engine = engine_for([reader], store=store)
    assert engine.can_admit(Batch("b", (reader,)), 0.0).reason == "r: stale_input"
    store.commit(k, 1.0, at=0.0, source_op_id="w", ttl_s=10.0, tolerance=1.0)
    assert engine.can_admit(Batch("b", (reader,)), 0.0)


def test_undeclared_outputs_are_refused():
    a = op("a", ["0"], writes=[("0", "x")])
    engine = engine_for([a])
    engine.admit(Batch("b", (a,)), 0.0)
    engine.finish_hardware("b", 1.0)
    engine.start_analyses(1.0)
    with pytest.raises(ValueError, match="undeclared"):
        engine.finish_analyze("a", 1.0, outputs={("0", "other"): 1.0})


def test_policy_that_chooses_nothing_stalls_loudly():
    engine = engine_for([op("a", ["0"])])
    with pytest.raises(PolicyStallError):
        engine.dispatch(NothingPolicy(), 0.0)


def test_waiting_on_quarantine_is_not_a_policy_stall():
    a, b = op("a", ["0"]), op("b", ["0"])
    engine = engine_for([a, b])
    engine.admit(Batch("b1", (a,)), 0.0)
    engine.finish_hardware("b1", 1.0, ambiguous=True)
    assert engine.dispatch(NothingPolicy(), 1.0) == []
    assert engine.status("b") == "ready"


def serial_reference(ops: list[TaskRun]) -> dict[tuple[str, str], Any]:
    store = ParamStore()
    for current in ops:
        inputs = {key: store.value(key) for key in sorted(current.reads)}
        for key in sorted(current.writes):
            store.commit(key, hashed_value(current, key, inputs), at=0.0, source_op_id="s")
    return store.values()


def random_plan(rng: np.random.Generator, count: int) -> list[TaskRun]:
    keys = [(str(q), name) for q in range(6) for name in ("a", "b")]
    ops = []
    for i in range(count):
        q = int(rng.integers(0, 5))
        site = f"{q}-{q + 1}" if rng.random() < 0.2 else str(q)
        reads = {keys[j] for j in rng.choice(len(keys), size=int(rng.integers(0, 3)))}
        writes = {keys[j] for j in rng.choice(len(keys), size=int(rng.integers(1, 3)))}
        task = f"T{int(rng.integers(0, 2))}"
        ops.append(op(f"op{i}", [site], reads=reads, writes=writes, task=task, tolerance=math.inf))
    return ops


@pytest.mark.parametrize("seed", range(20))
def test_random_schedules_are_conflict_serializable(seed):
    rng = np.random.default_rng(seed)
    ops = random_plan(rng, 40)
    device = line_device(6, mux_size=2)
    prof = profile(max_batch_size=4, memory_mib_per_target=120.0, memory_budget_mib=600.0)
    sim = Simulator(
        device,
        prof,
        RandomPolicy(seed),
        config=SimConfig(
            seed=seed, duration_noise=0.5, retry_prob=0.2, max_attempts=50, max_refresh_rounds=0
        ),
        value_fn=hashed_value,
    )
    metrics = sim.run(ops)
    assert metrics.status_counts == {"committed": len(ops)}
    assert metrics.final_values == serial_reference(ops)
    assert metrics.peak_memory_mib <= 600.0


def test_probing_inside_a_selection_keeps_the_selection():
    a, b = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([a, b])
    view = Context(engine, 0.0)
    tx = view.begin()
    assert tx.add(a)
    assert view.can_admit(Batch("probe", (b,))).reason == "b: busy:ro:0"
    assert [batch.op_ids for batch in tx.batches()] == [("a",)]
    engine.rollback()
    assert view.can_admit(Batch("probe", (b,)))


def test_a_read_modify_write_of_several_outputs_keeps_them_all_valid():
    freq, amp = ("0", "qubit_frequency"), ("0", "control_amplitude")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="bring_up")
    store.commit(amp, 0.1, at=0.0, source_op_id="bring_up")
    chevron = op("chevron", ["0"], reads=[freq, amp], writes=[freq, amp])
    rabi = op("rabi", ["0"], reads=[freq, amp], writes=[("0", "rabi")])
    kernel = engine_for([chevron, rabi], store=store)
    kernel.admit(Batch("b1", (chevron,)), 1.0)
    kernel.finish_hardware("b1", 2.0)
    kernel.start_analyses(2.0)
    kernel.finish_analyze("chevron", 2.0, outputs={freq: 5.5, amp: 0.2})
    assert kernel.commit("chevron", 2.0)
    for key in (freq, amp):
        record = store.current(key)
        assert record is not None and record.invalidated_by is None
    assert kernel.can_admit(Batch("b2", (rabi,)), 3.0)
