"""Edge cases of the runner safety model: fused-batch input validation, snapshot isolation
and lookup precedence, full output revalidation, transitive and in-flight refresh
ordering, admission and preparation timing, interrupts, runner clocks, fusion identity,
and failure diagnostics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BeforeTaskRunHook,
    InputParameterSpec,
    PostProcessResult,
    RunResult,
)
from qdash.workflow.v2 import (
    BatchPolicy,
    Engine,
    HardwareProfile,
    ParamStore,
    Runner,
    TaskCall,
    TaskRun,
    plan_from_calls,
)
from qdash.workflow.v2.model import Batch
from qdash.workflow.v2.runner import _SnapshotProvider

from .test_runner import (
    FREQ,
    REGISTRY,
    AmplitudeRunner,
    CheckAmplitude,
    CheckFreq,
    FakeBackend,
    FakeModes,
    make_runner,
    seeded_store,
)
from .test_runner_safety import Aliased, FuseEverything, MutateStore, lo_device
from .v2_helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.v2 import Context


class BoundedAmplitude(CheckAmplitude):
    name = "BoundedAmplitude"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.required_database(greater_than=0)
    }


@pytest.mark.parametrize(("q0", "q1"), [(-1.0, 5.0), (None, 5.0)], ids=["negative", "missing"])
def test_fused_batch_validates_every_target_even_without_runner_inputs(q0, q1):
    backend = FakeBackend()
    registry = {**REGISTRY, "BoundedAmplitude": BoundedAmplitude}
    seeds = {"q1": q1} if q0 is None else {"q0": q0, "q1": q1}
    runner = make_runner(backend, store=seeded_store(**seeds))
    runner.task_registry = registry
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("BoundedAmplitude")], registry))
    assert all(e[0] != "batch" for e in backend.events)
    assert set(summary.failed_ops) == {"step:BoundedAmplitude@0", "step:BoundedAmplitude@1"}
    assert all("not started" in summary.errors[i] for i in summary.failed_ops)
    assert ("0", "amplitude") not in summary.final_values


def test_snapshot_records_are_fresh_copies_for_qubits_and_couplings():
    provider = _SnapshotProvider(
        {"0": {FREQ: {"value": 5.0, "unit": ""}}, "0-1": {"cr": {"value": 1.0, "unit": ""}}}
    )
    for read in (provider.get_qubit_calibration_data, provider.get_coupling_calibration_data):
        target = "0" if read == provider.get_qubit_calibration_data else "0-1"
        records = dict(read(target))
        name = next(iter(records))
        records[name]["value"] = 123.0
        assert read(target)[name]["value"] != 123.0


class EditsWhatItReads(CheckFreq):
    name = "EditsWhatItReads"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        backend.get_qubit_calibration_data(qid)[FREQ]["value"] = 123.0
        assert backend.get_qubit_calibration_data(qid)[FREQ]["value"] == 5.0
        return super().run(backend, qid)


def test_a_task_editing_its_records_cannot_change_the_snapshot():
    registry = {**REGISTRY, "EditsWhatItReads": EditsWhatItReads}
    runner = Runner(lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0))
    summary = runner.run(plan_from_calls(["0"], [TaskCall("EditsWhatItReads")], registry))
    assert summary.status_counts == {"committed": 1}
    assert summary.final_values[("0", FREQ)] == 5.0


def test_a_valid_primary_is_not_blocked_by_a_lapsed_alias():
    backend = FakeBackend()
    registry = {**REGISTRY, "Aliased": Aliased}
    store = ParamStore()
    store.commit(("0", FREQ), 6.0, at=0.0, source_op_id="seed")
    store.commit(("0", "freq"), 9.0, at=0.0, source_op_id="seed", ttl_s=1.0)
    store.commit(("0", "other"), 1.0, at=0.0, source_op_id="seed")
    store.invalidate(("0", "freq"), by="drift")
    runner = Runner(lo_device(), backend, registry, store=store, clock=lambda: 0.0)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("Aliased")], registry), now=5.0)
    assert summary.status_counts == {"committed": 1}
    assert summary.measured["step:Aliased@0"] == {FREQ: 6.0}
    assert len([e for e in backend.events if e[0] == "run"]) == 1


def plant(field: str, value: object) -> type[CheckFreq]:
    class Planted(CheckFreq):
        name = "Planted"

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            result = self.accept(outputs={FREQ: (6.0, 0.1)})
            result.output_parameters[FREQ].__dict__[field] = value
            return result

    return Planted


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("value", np.float32("nan")),
        ("value", np.bool_(True)),
        ("value", Decimal("NaN")),
        ("value", Decimal("Infinity")),
        ("error", math.nan),
        ("error", np.float64("inf")),
        ("value", np.complex64(3 + 4j)),
        ("value", np.complex64(complex(3, math.nan))),
        ("value", 3 + 4j),
    ],
    ids=[
        "np-nan",
        "np-bool",
        "decimal-nan",
        "decimal-inf",
        "error-nan",
        "error-np-inf",
        "np-complex",
        "np-complex-nan",
        "complex",
    ],
)
def test_planted_invalid_outputs_never_reach_the_store(field, value):
    task = plant(field, value)
    registry = {**REGISTRY, task.name: task}
    runner = Runner(lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0))
    summary = runner.run(plan_from_calls(["0"], [TaskCall(task.name)], registry))
    assert summary.failed_ops == ("step:Planted@0",)
    assert field in summary.errors["step:Planted@0"]
    assert summary.final_values == {("0", FREQ): 5.0}


def test_finite_numpy_outputs_are_accepted():
    task = plant("value", np.float32(6.5))
    registry = {**REGISTRY, task.name: task}
    runner = Runner(lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0))
    summary = runner.run(plan_from_calls(["0"], [TaskCall(task.name)], registry))
    assert summary.status_counts == {"committed": 1}


def drive(engine: Engine, outputs: Mapping[str, Mapping[Any, Any]]) -> list[set[str]]:
    """Run the engine to completion; returns the ops admitted together in each round."""
    rounds: list[set[str]] = []
    t = 10.0
    while batches := engine.dispatch(BatchPolicy(), t):
        rounds.append({i for batch in batches for i in batch.op_ids})
        for batch in batches:
            engine.finish_hardware(batch.batch_id, t)
        for started in engine.start_analyses(t):
            engine.finish_analyze(started.op_id, t, outputs=outputs.get(started.op_id, {}))
            engine.commit(started.op_id, t)
        t += 1.0
    return rounds


@pytest.mark.parametrize("fast", [True, False])
def test_refresh_respects_transitive_ancestors_of_pinned_ops(fast):
    x, y, z = ("0", "x"), ("0", "y"), ("0", "z")
    a = op("a", ["0"], writes=[x, y])
    b = op("b", ["1"], reads=[x], writes=[x, z])
    d = op("d", ["2"], reads=[z], writes=[y])
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"), fast_paths=fast)
    engine.submit([a, b, d])
    engine.admit(Batch("ba", (a,)), 0.0)
    engine.finish_hardware("ba", 1.0)
    engine.start_analyses(1.0)
    engine.finish_analyze("a", 1.0, outputs={x: 1.0, y: 1.0})
    assert engine.commit("a", 1.0)
    engine.submit([op("a~r1", ["0"], writes=[x, y])], 2.0, refresh=True)
    engine.submit([op("c", ["3"], reads=[x])], 2.0)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert {"b", "d"} <= refreshed.preds | engine.ancestors("a~r1")
    assert engine._deps.writers(x) == ("a", "b", "a~r1")
    rounds = drive(
        engine,
        {"b": {x: 2.0, z: 2.0}, "d": {y: 3.0}, "a~r1": {x: 4.0, y: 4.0}},
    )
    order = [i for r in rounds for i in sorted(r)]
    assert order.index("b") < order.index("d") < order.index("a~r1") < order.index("c")
    assert all(not {"a~r1", "c"} <= r and not {"b", "a~r1"} <= r for r in rounds)
    assert engine.store.value(x) == 4.0


def test_refresh_waits_for_a_reader_still_in_flight():
    k = ("0", "k")
    w = op("w", ["0"], writes=[k])
    e = op("e", ["1"], reads=[k])
    m = op("m", ["2"], reads=[k], writes=[k])
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit([w, e, m])
    engine.admit(Batch("bw", (w,)), 0.0)
    engine.finish_hardware("bw", 1.0)
    engine.start_analyses(1.0)
    engine.finish_analyze("w", 1.0, outputs={k: 1.0})
    assert engine.commit("w", 1.0)
    engine.admit(Batch("be", (e,)), 2.0)
    assert engine.status("e") == "hardware"
    assert engine.status("m") == "pending"
    engine.submit([op("w~r1", ["3"], writes=[k])], 2.0, refresh=True)
    refreshed, rewriter = engine.state("w~r1"), engine.state("m")
    assert refreshed is not None and rewriter is not None
    assert "e" in refreshed.preds
    assert "m" not in refreshed.preds
    assert "w~r1" in rewriter.preds
    assert engine.status("w~r1") == "pending"


class ExpiredFirst:
    """Proposes a batch the engine must reject before one it can admit."""

    def __init__(self, stale: TaskRun, fresh: TaskRun) -> None:
        self.stale, self.fresh = stale, fresh

    def select(self, view: Context) -> tuple[Batch, ...]:
        return (Batch("x", (self.stale,), "qubit"), Batch("y", (self.fresh,), "qubit"))


def test_a_rejected_first_proposal_is_not_a_stall():
    store = ParamStore()
    store.commit(("0", FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=1.0)
    plan = plan_from_calls(["0", "2"], [TaskCall("CheckFreq")], REGISTRY, backend=FakeBackend())
    engine = Engine(lo_device(), HardwareProfile("p"), store=store)
    engine.submit(plan.ops)
    admitted = engine.dispatch(ExpiredFirst(*plan.ops), 5.0, max_batches=1)
    assert [b.op_ids for b in admitted] == [("step:CheckFreq@2",)]
    backend = FakeBackend()
    runner = Runner(
        lo_device(),
        backend,
        REGISTRY,
        policy=ExpiredFirst(*plan.ops),
        store=store,
        clock=lambda: 0.0,
    )
    runner.run(plan, now=5.0)
    assert backend.events == [("run", "CheckFreq", "2")]


class SlowPreparation(CheckFreq):
    name = "SlowPreparation"

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        assert isinstance(backend, TimedBackend)
        backend.time += 10.0


class TimedBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.time = 0.0


def test_an_input_lapsing_during_preparation_cancels_the_measurement():
    backend = TimedBackend()
    registry = {**REGISTRY, "SlowPreparation": SlowPreparation}
    store = ParamStore()
    store.commit(("0", FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=5.0)
    runner = Runner(lo_device(), backend, registry, store=store, clock=lambda: backend.time)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("SlowPreparation")], registry), now=0.0)
    assert backend.events == []
    assert summary.status_counts == {"ready": 1}
    engine = runner.engine
    assert engine is not None
    assert engine.events.of_kind("cancel")
    assert store.version(("0", FREQ)) == 1


class Interrupted(CheckFreq):
    name = "Interrupted"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        raise KeyboardInterrupt


class RefusesToRestore(FakeBackend):
    @override
    def bind_calibration_data_provider(self, provider: Any) -> None:
        if provider == "previous":
            raise RuntimeError("cannot restore")
        super().bind_calibration_data_provider(provider)


def test_an_interrupt_quarantines_and_propagates():
    backend = FakeBackend()
    previous = _SnapshotProvider({})
    backend.bind_calibration_data_provider(previous)
    registry = {**REGISTRY, "Interrupted": Interrupted}
    runner = Runner(lo_device(), backend, registry, store=seeded_store(q0=5.0))
    with pytest.raises(KeyboardInterrupt):
        runner.run(plan_from_calls(["0"], [TaskCall("Interrupted")], registry))
    assert "lo" in runner.quarantined
    assert backend._calibration_data_provider is previous


def test_a_failing_provider_restore_keeps_the_quarantine():
    backend = RefusesToRestore()
    backend._calibration_data_provider = "previous"  # ty: ignore[invalid-assignment]
    runner = Runner(lo_device(), backend, REGISTRY, store=seeded_store(q0=5.0))
    with pytest.raises(RuntimeError, match="cannot restore"):
        runner.run(plan_from_calls(["0"], [TaskCall("Crashing")], REGISTRY))
    assert "lo" in runner.quarantined


def test_idle_time_between_runs_counts():
    box = [0.0]
    runner = Runner(
        lo_device(), FakeBackend(), REGISTRY, store=seeded_store(q0=5.0), clock=lambda: box[0]
    )
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    box[0] = 50.0
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    record = runner.store.current(("0", FREQ))
    assert record is not None
    assert record.valid_from == 50.0
    runner.run(plan_from_calls(["1"], [TaskCall("CheckFreq")], REGISTRY), now=10.0)
    assert runner.now() == 50.0


def test_different_call_ids_never_fuse():
    one = plan_from_calls(["0"], [TaskCall("CheckAmplitude", call_id="a")], REGISTRY).ops[0]
    two = plan_from_calls(["1"], [TaskCall("CheckAmplitude", call_id="b")], REGISTRY).ops[0]
    engine = Engine(lo_device(), FuseEverything("all", max_batch_size=8))
    engine.submit([one, two])
    assert engine.can_admit(Batch("both", (one, two), one.mode), 0.0).reason.endswith("not_fusable")


def test_retry_exhaustion_is_reported():
    store = seeded_store(q0=5.0)
    hook = MutateStore(store)

    class MutatingBackend(FakeBackend):
        capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), hook)

    runner = Runner(lo_device(), MutatingBackend(), REGISTRY, store=store, clock=lambda: 0.0)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert "inputs kept changing" in summary.errors["step:CheckFreq@0"]


def finish(engine: Engine, op_id: str, now: float, outputs: Mapping[Any, Any]) -> bool:
    state = engine.state(op_id)
    assert state is not None and state.batch_id is not None
    engine.finish_hardware(state.batch_id, now)
    engine.start_analyses(now)
    engine.finish_analyze(op_id, now, outputs=outputs)
    return engine.commit(op_id, now)


def committed_order(engine: Engine) -> list[str]:
    return [e.op_ids[0] for e in engine.events.of_kind("committed")]


def test_refresh_waits_only_for_the_running_reader_not_the_unstarted_rewriter():
    x = ("0", "x")
    a = op("a", ["0"], writes=[x], validity_ttl_s=5.0)
    q = op("q", ["1"], reads=[x], writes=[("1", "q")])
    b = op("b", ["2"], reads=[x], writes=[x])
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit([a, q, b])
    engine.admit(Batch("ba", (a,)), 0.0)
    assert finish(engine, "a", 0.5, {x: 1.0})
    engine.admit(Batch("bq", (q,)), 1.0)
    engine.finish_hardware("bq", 2.0)
    engine.start_analyses(2.0)
    assert engine.status("q") == "analyzing"
    engine.submit([op("a~r1", ["3"], writes=[x], validity_ttl_s=5.0)], 7.0, refresh=True)
    refreshed, rewriter = engine.state("a~r1"), engine.state("b")
    assert refreshed is not None and rewriter is not None
    assert "q" in refreshed.preds
    assert "b" not in refreshed.preds
    assert "a~r1" in rewriter.preds
    engine.finish_analyze("q", 8.0, outputs={("1", "q"): 1.0})
    assert engine.commit("q", 8.0)
    engine.admit(Batch("br", (refreshed.op,)), 8.0)
    assert finish(engine, "a~r1", 9.0, {x: 2.0})
    engine.admit(Batch("bb", (b,)), 9.0)
    assert finish(engine, "b", 10.0, {x: 3.0})
    assert committed_order(engine) == ["a", "q", "a~r1", "b"]


def test_refresh_waits_for_the_running_writer_before_the_deferred_chain():
    x = ("0", "x")
    a = op("a", ["0"], writes=[x])
    w = op("w", ["1"], writes=[x])
    b = op("b", ["2"], reads=[x], writes=[x])
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit([a, w, b])
    engine.admit(Batch("ba", (a,)), 0.0)
    assert finish(engine, "a", 0.5, {x: 1.0})
    engine.admit(Batch("bw", (w,)), 1.0)
    engine.submit([op("a~r1", ["3"], writes=[x])], 1.0, refresh=True)
    refreshed = engine.state("a~r1")
    assert refreshed is not None
    assert "w" in refreshed.preds
    assert engine._deps.writers(x) == ("a", "w", "a~r1", "b")
    assert not engine.can_admit(Batch("br", (refreshed.op,)), 1.5)
    assert finish(engine, "w", 2.0, {x: 2.0})
    engine.admit(Batch("br", (refreshed.op,)), 2.0)
    assert finish(engine, "a~r1", 3.0, {x: 3.0})
    engine.admit(Batch("bb", (b,)), 3.0)
    assert finish(engine, "b", 4.0, {x: 4.0})
    assert committed_order(engine) == ["a", "w", "a~r1", "b"]
    assert engine.store.value(x) == 4.0


class SlowRunner(AmplitudeRunner):
    """Spends 3 s per target resolving inputs, on the backend's clock."""

    @override
    def resolve_inputs(self, backend: Any, qid: str) -> None:
        backend.time += 3.0
        super().resolve_inputs(backend, qid)


class SlowAmplitude(CheckAmplitude):
    name = "SlowAmplitude"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = SlowRunner()


def test_the_pre_measurement_check_uses_the_fused_batch_duration():
    backend = TimedBackend()
    registry = {**REGISTRY, "SlowAmplitude": SlowAmplitude}
    store = ParamStore()
    for qid in ("0", "1"):
        store.commit((qid, FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=10.0)
    profile = HardwareProfile("p", max_batch_size=8, stage_per_target_s={"upload": 2.0})
    runner = Runner(
        lo_device(),
        backend,
        registry,
        profile=profile,
        policy=BatchPolicy(),
        store=store,
        clock=lambda: backend.time,
    )
    summary = runner.run(
        plan_from_calls(["0", "1"], [TaskCall("SlowAmplitude")], registry), now=0.0
    )
    engine = runner.engine
    assert engine is not None
    assert engine.events.of_kind("cancel")
    assert all(e[0] != "batch" for e in backend.events)
    assert summary.batches_executed == len([e for e in backend.events if e[0] == "run"])


@dataclass(frozen=True)
class PublishOnce(BeforeTaskRunHook):
    """Moves the clock and publishes a fresh value the first time a task prepares."""

    backend: TimedBackend
    store: ParamStore

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        if self.backend.time == 0.0:
            self.backend.time = 2.0
            self.store.commit((qid, FREQ), 6.0, at=2.0, source_op_id="publisher", ttl_s=100.0)


def test_a_replaced_snapshot_is_never_measured():
    store = ParamStore()
    store.commit(("0", FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=100.0)

    class PublishingBackend(TimedBackend):
        pass

    backend = PublishingBackend()
    PublishingBackend.capabilities = (FakeModes(), PublishOnce(backend, store))
    runner = Runner(lo_device(), backend, REGISTRY, store=store, clock=lambda: backend.time)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY), now=0.0)
    assert summary.measured == {"step:CheckFreq@0": {FREQ: 6.0}}
    assert summary.batches_executed == 1
    engine = runner.engine
    assert engine is not None
    assert len(engine.events.of_kind("cancel")) == 1


def test_stale_commits_during_analysis_stay_bounded():
    k = ("0", "k")
    reader = op("r", ["1"], reads=[k], writes=[("1", "y")])
    store = ParamStore()
    store.commit(k, 1.0, at=0.0, source_op_id="seed")
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"), store=store)
    engine.submit([reader])
    for attempt in range(3):
        engine.admit(Batch(f"b{attempt}", (reader,)), float(attempt))
        store.commit(k, 2.0 + attempt, at=float(attempt), source_op_id="external")
        assert not finish(engine, "r", float(attempt), {("1", "y"): 0.0})
    assert engine.status("r") == "failed"
    assert "inputs kept changing" in engine.failure_reason("r")


class OverlappingInputs(CheckFreq):
    """``FREQ`` falls back to ``legacy``, which is also a direct input of its own."""

    name = "OverlappingInputs"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0, parameter_aliases=("legacy",)),
        "legacy_direct": InputParameterSpec.database_or_default(
            default=1.0, parameter_name="legacy"
        ),
    }


def test_an_input_that_is_also_another_inputs_alias_is_still_checked():
    backend = FakeBackend()
    registry = {**REGISTRY, "OverlappingInputs": OverlappingInputs}
    store = ParamStore()
    store.commit(("0", FREQ), 6.0, at=0.0, source_op_id="seed")
    store.commit(("0", "legacy"), 9.0, at=0.0, source_op_id="seed", ttl_s=1.0)
    runner = Runner(lo_device(), backend, registry, store=store, clock=lambda: 0.0)
    runner.run(plan_from_calls(["0"], [TaskCall("OverlappingInputs")], registry), now=5.0)
    assert backend.events == []


def test_a_shadowed_alias_is_not_a_dependency_of_the_result():
    registry = {**REGISTRY, "Aliased": Aliased}
    store = ParamStore()
    store.commit(("0", FREQ), 6.0, at=0.0, source_op_id="seed")
    store.commit(("0", "freq"), 9.0, at=0.0, source_op_id="seed")
    runner = Runner(lo_device(), FakeBackend(), registry, store=store, clock=lambda: 0.0)
    runner.run(plan_from_calls(["0"], [TaskCall("Aliased")], registry), now=1.0)
    record = store.current(("0", FREQ))
    assert record is not None and record.source_op_id == "step:Aliased@0"
    assert ("0", "freq") not in record.dependency_versions
    store.commit(("0", "freq"), 99.0, at=2.0, source_op_id="later")
    assert store.is_valid(("0", FREQ), 3.0)
