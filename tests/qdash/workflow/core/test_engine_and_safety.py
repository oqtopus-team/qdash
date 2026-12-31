"""Admission engine: resource kinds, memory backpressure, batch completion, quarantine,
stalls, and randomized conflict-serializability against a serial run."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from typing_extensions import override

from qdash.workflow.core.operation import Batch, HardwareProfile, TaskRun
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.policy import BatchPolicy, SerialPolicy
from qdash.workflow.core.resources import Claim, ResourceSpec, ResourceTracker
from qdash.workflow.core.scheduler import AdmissionError, OpOutcome, PolicyStallError, Scheduler

from ._sim import SimConfig, Simulator
from .helpers import (
    NothingPolicy,
    RandomPolicy,
    complete,
    hashed_value,
    line_device,
    op,
    profile,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def engine_for(ops, *, device=None, prof=None, **kwargs) -> Scheduler:
    engine = Scheduler(device or line_device(4), prof or profile(), **kwargs)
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
    assert metrics.status_counts == {"succeeded": 16}
    assert metrics.peak_memory_mib == pytest.approx(480.0)
    admitted = sim.scheduler.events.of_kind("admit")
    assert max(len(e.op_ids) for e in admitted) == 4
    assert len(admitted) == 4


def test_a_batch_holds_its_claims_until_it_completes():
    first, second = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([first, second])
    batch = Batch("b1", (first,))
    engine.admit(batch, 0.0)
    assert engine.status("a") == "running"
    assert not engine.can_admit(Batch("b2", (second,)), 1.0)
    complete(engine, batch, 2.0)
    assert engine.status("a") == "succeeded"
    engine.admit(Batch("b2", (second,)), 2.0)
    assert engine.busy_s["ro:0"] == pytest.approx(2.0)


@pytest.mark.parametrize(
    "unstorable",
    [object(), np.array([object()], dtype=object)],
    ids=["object", "object-array"],
)
def test_an_unstorable_output_leaves_only_its_op_ambiguous(unstorable):
    x, y = ("0", "x"), ("1", "y")
    a, b = op("a", ["0"], writes=[x]), op("b", ["1"], writes=[y])
    reader = op("r", ["2"], reads=[x], on_failure="continue")
    engine = engine_for([a, b, reader], prof=profile(max_batch_size=4))
    batch = Batch("fused", (a, b))
    engine.admit(batch, 0.0)
    complete(engine, batch, 1.0, {"a": {x: unstorable}, "b": {y: 2.0}})
    assert (engine.status("a"), engine.status("b")) == ("ambiguous", "succeeded")
    assert "published but not stored" in engine.failure_reason("a")
    assert engine.status("r") == "skipped"
    assert engine.hardware_in_flight == 0 and engine.in_flight == 0
    assert engine.running_modes() == set() and engine.tracker.holder_count == 0
    assert engine.store.value(y) == 2.0 and engine.store.current(x) is None


def test_completing_an_unknown_batch_or_op_changes_nothing():
    a = op("a", ["0"])
    engine = engine_for([a])
    with pytest.raises(ValueError, match="not running"):
        engine.complete_batch("b1", {}, 0.0)
    engine.admit(Batch("b1", (a,)), 0.0)
    with pytest.raises(ValueError, match="has no ops"):
        engine.complete_batch("b1", {"other": OpOutcome("succeeded")}, 1.0)
    assert engine.status("a") == "running" and engine.hardware_in_flight == 1


def test_ambiguous_failure_quarantines_and_never_replays():
    a, b, c = op("a", ["0"]), op("b", ["1"]), op("c", ["2"])
    engine = engine_for([a, b, c])
    engine.admit(Batch("b1", (a,)), 0.0)
    engine.complete_batch("b1", {}, 1.0, ambiguous=True)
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
    for event in sim.scheduler.events.of_kind("ambiguous"):
        admits = [e for e in sim.scheduler.events.of_kind("admit") if event.op_ids[0] in e.op_ids]
        assert len(admits) == 1


def test_failure_stops_or_continues_dependents():
    k = ("0", "x")
    stop = [op("w", ["0"], writes=[k]), op("r", ["1"], reads=[k]), op("rr", ["2"], reads=[k])]
    engine = engine_for(stop)
    engine.admit(Batch("b", (stop[0],)), 0.0)
    complete(engine, Batch("b", (stop[0],)), 1.0, failed=["w"])
    assert [engine.status(i) for i in ("w", "r", "rr")] == ["failed", "skipped", "skipped"]
    assert engine.failure_reason("r") == "skipped: w did not succeed"
    go_on = [op("w", ["0"], writes=[k], on_failure="continue"), op("r", ["1"], reads=[k])]
    engine = engine_for(go_on)
    engine.admit(Batch("b", (go_on[0],)), 0.0)
    complete(engine, Batch("b", (go_on[0],)), 1.0, failed=["w"])
    assert engine.status("r") == "ready"


def test_an_op_whose_input_changed_while_it_ran_is_never_run_again():
    k, y = ("0", "x"), ("1", "y")
    store = ParamStore()
    store.commit(k, 1.0, at=0.0, source_op_id="seed")
    reader = op("r", ["1"], reads=[k], writes=[y])
    engine = engine_for([reader], store=store)
    batch = Batch("b", (reader,))
    engine.admit(batch, 0.0)
    store.commit(k, 2.0, at=0.5, source_op_id="external")
    engine.complete_batch(
        "b", {"r": OpOutcome("succeeded", published={y: 3.0}, revisions={y: 7})}, 1.0
    )
    # What ran and was persisted stands: never ready again, never admitted twice.
    assert engine.status("r") == "succeeded"
    assert engine.dispatch(SerialPolicy(), 1.0) == []
    assert len(engine.events.of_kind("admit")) == 1
    assert engine.events.of_kind("stale_inputs")[0].op_ids == ("r",)
    stored = store.current(y)
    assert stored is not None and (stored.value, stored.revision) == (3.0, 7)
    assert stored.calibrated_at == 1.0 and stored.dependency_versions == {k: 1}


def test_a_change_before_measuring_requeues_the_batch():
    k = ("0", "x")
    reader = op("r", ["1"], reads=[k])
    engine = engine_for([reader], max_attempts=2)
    engine.admit(Batch("b", (reader,)), 0.0)
    engine.store.commit(k, 1.0, at=0.5, source_op_id="external")
    assert engine.batch_inputs_changed("b")
    engine.cancel("b", 0.5, spend_attempt=True)
    assert engine.status("r") == "ready"


def test_inputs_must_stay_valid_through_acquisition():
    k = ("0", "x")
    reader = op("r", ["1"], reads=[k])
    store = ParamStore()
    store.commit(k, 1.0, at=0.0, source_op_id="w", ttl_s=1.5)
    engine = engine_for([reader], store=store)
    assert engine.can_admit(Batch("b", (reader,)), 0.0).reason == "r: stale_input"
    store.commit(k, 1.0, at=0.0, source_op_id="w", ttl_s=10.0, tolerance=1.0)
    assert engine.can_admit(Batch("b", (reader,)), 0.0)


@pytest.mark.parametrize(
    "published",
    [{("0", "other"): 1.0}, {}],
    ids=["undeclared", "missing"],
)
def test_outputs_that_do_not_match_the_plan_fail_the_op(published):
    a = op("a", ["0"], writes=[("0", "x")])
    engine = engine_for([a])
    batch = Batch("b", (a,))
    engine.admit(batch, 0.0)
    complete(engine, batch, 1.0, {"a": published})
    assert engine.status("a") == "failed"
    assert "outputs do not match the plan" in engine.failure_reason("a")
    assert engine.store.keys() == ()


def test_policy_that_chooses_nothing_stalls_loudly():
    engine = engine_for([op("a", ["0"])])
    with pytest.raises(PolicyStallError):
        engine.dispatch(NothingPolicy(), 0.0)


def test_waiting_on_quarantine_is_not_a_policy_stall():
    a, b = op("a", ["0"]), op("b", ["0"])
    engine = engine_for([a, b])
    engine.admit(Batch("b1", (a,)), 0.0)
    engine.complete_batch("b1", {}, 1.0, ambiguous=True)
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
        config=SimConfig(seed=seed, duration_noise=0.5, max_attempts=50, max_refresh_rounds=0),
        value_fn=hashed_value,
    )
    metrics = sim.run(ops)
    assert metrics.status_counts == {"succeeded": len(ops)}
    assert metrics.final_values == serial_reference(ops)
    assert metrics.peak_memory_mib <= 600.0


@pytest.mark.parametrize(
    "later",
    [Claim("x"), Claim("slots", 1.5), Claim("lo", mode=None)],
    ids=["contended", "non-integral", "modeless"],
)
def test_a_refused_claim_set_holds_nothing_of_its_earlier_claims(later):
    tracker = ResourceTracker(
        {
            "x": ResourceSpec("x"),
            "slots": ResourceSpec("slots", "count", 2),
            "mem": ResourceSpec("mem", "budget", 100.0),
            "lo": ResourceSpec("lo", "mode"),
        }
    )
    tracker.acquire("busy", [Claim("x")])
    claims = [Claim("slots"), Claim("mem", 60.0), Claim("lo", mode="q"), later]
    with pytest.raises((AdmissionError, ValueError)):
        tracker.acquire("h", claims)
    assert tracker.holders("slots") == tracker.holders("mem") == tracker.holders("lo") == {}
    assert (tracker.used("slots"), tracker.used("mem"), tracker.mode("lo")) == (0.0, 0.0, None)
    assert tracker.holder_count == 1


def test_a_batch_refused_by_a_later_op_holds_nothing():
    device = line_device(
        4, mux_size=1, extra={"slots": ResourceSpec("slots", "count", 2)},
        drive_extra={str(i): [Claim("slots")] for i in range(4)},
    )  # fmt: skip
    a, b, c = op("a", ["0"]), op("b", ["1"]), op("c", ["2"])
    engine = engine_for([a, b, c], device=device, prof=profile(max_batch_size=4))
    with pytest.raises(AdmissionError, match="c: capacity:slots"):
        engine.admit(Batch("abc", (a, b, c)), 0.0)
    assert engine.tracker.holder_count == 0 and len(engine.active) == 0
    assert engine.tracker.used("slots") == 0.0
    assert {engine.status(i) for i in "abc"} == {"ready"}


def test_a_read_modify_write_of_several_outputs_keeps_them_all_valid():
    freq, amp = ("0", "qubit_frequency"), ("0", "control_amplitude")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="bring_up")
    store.commit(amp, 0.1, at=0.0, source_op_id="bring_up")
    chevron = op("chevron", ["0"], reads=[freq, amp], writes=[freq, amp])
    rabi = op("rabi", ["0"], reads=[freq, amp], writes=[("0", "rabi")])
    kernel = engine_for([chevron, rabi], store=store)
    batch = Batch("b1", (chevron,))
    kernel.admit(batch, 1.0)
    complete(kernel, batch, 2.0, {"chevron": {freq: 5.5, amp: 0.2}})
    assert kernel.status("chevron") == "succeeded"
    for key in (freq, amp):
        record = store.current(key)
        assert record is not None and record.invalidated_by is None
    assert kernel.can_admit(Batch("b2", (rabi,)), 3.0)


def test_a_failing_dispatch_unwinds_what_it_admitted():
    device = line_device(
        4,
        mux_size=1,
        extra={"slots": ResourceSpec("slots", "count", 4)},
        drive_extra={"0": [Claim("slots")], "1": [Claim("slots", 1.5)], "2": [Claim("slots")]},
    )
    a, b, running = op("a", ["0"]), op("b", ["1"]), op("c", ["2"])
    engine = engine_for([running, a, b], device=device, prof=profile(max_batch_size=1))
    engine.admit(Batch("before", (running,)), 0.0)
    held = engine.tracker.holders("slots")
    # Batch 1 (op a) is admitted, then op b's malformed claim raises.
    with pytest.raises(ValueError, match="integral"):
        engine.dispatch(BatchPolicy(), 0.0)
    for unwound in ("a", "b"):
        state = engine.state(unwound)
        assert state is not None and (state.status, state.attempts) == ("ready", 0)
    assert engine.status("c") == "running" and engine.tracker.holders("slots") == held
    assert engine.in_flight == 1 and engine.tracker.holder_count == 1
    assert [o.op_id for o in engine.active] == ["c"]
    assert engine.last_mode == "default"


class ByTaskOnly(HardwareProfile):
    """A coarse compatibility key that leaves the mode out."""

    @override
    def batch_compatibility_key(self, op: TaskRun) -> str:
        return op.task_name


@pytest.mark.parametrize("expired", [False, True], ids=["both-valid", "a-expired"])
def test_ops_of_two_modes_under_one_key_are_proposed_apart(expired):
    k = ("0", "k")
    store = ParamStore()
    store.commit(k, 1.0, at=0.0, source_op_id="seed", ttl_s=0.5 if expired else None)
    in_a, in_b = op("x", ["0"], reads=[k], mode="a"), op("y", ["1"], mode="b")
    engine = Scheduler(
        line_device(4, mux_size=1), ByTaskOnly("coarse", max_batch_size=4), store=store
    )
    engine.submit([in_a, in_b])
    admitted = engine.dispatch(BatchPolicy(), 1.0)
    expected = [("y",)] if expired else [("x",), ("y",)]
    assert sorted(b.op_ids for b in admitted) == expected
    assert all(len({o.mode for o in b.ops}) == 1 for b in admitted)


class InterruptedOnB(HardwareProfile):
    """The operator interrupts while op ``b``'s batch is being admitted."""

    @override
    def estimate_hardware_duration(self, batch: Batch | Sequence[TaskRun]) -> float:
        ops = batch.ops if isinstance(batch, Batch) else batch
        if any(o.op_id == "b" for o in ops):
            raise KeyboardInterrupt
        return super().estimate_hardware_duration(batch)


def test_an_interrupted_dispatch_unwinds_what_it_admitted():
    a, b = op("a", ["0"]), op("b", ["1"])
    engine = engine_for([a, b], device=line_device(4, mux_size=1), prof=InterruptedOnB("p"))
    with pytest.raises(KeyboardInterrupt):
        engine.dispatch(BatchPolicy(), 0.0)
    for unwound in ("a", "b"):
        state = engine.state(unwound)
        assert state is not None and (state.status, state.attempts) == ("ready", 0)
    assert engine.in_flight == 0 and engine.tracker.holder_count == 0
    assert len(engine.active) == 0 and engine.last_mode is None
    assert [b.op_ids for b in engine.dispatch(SerialPolicy(), 1.0)] == [("a",)]
