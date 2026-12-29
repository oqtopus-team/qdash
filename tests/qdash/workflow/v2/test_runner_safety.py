"""Safety regressions of the V2 runner and its core: one-batch admission (B1), effective
input validation (B2), admission-bound inputs and bounded retries (B3), no fused overrides
(B4), output validation (B5), multi-key refresh (B6), runner reuse (I1), hook order (I2),
mandatory fusion rules (I3), and coupling target syntax (I4)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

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
    Device,
    Engine,
    HardwareProfile,
    ParamStore,
    PlanBuilder,
    Runner,
    TargetId,
    TaskCall,
    TaskRun,
    plan_from_calls,
    task_spec_from_base_task,
)
from qdash.workflow.v2.model import Batch, Claim, ResourceSpec

from .test_runner import (
    FREQ,
    REGISTRY,
    CheckFreq,
    FakeBackend,
    FakeModes,
    make_runner,
    seeded_store,
)
from .v2_helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.v2.plan import CalibrationPlan


def lo_device() -> Device:
    """Four qubits with their own lines that all share one LO setting (a mode resource)."""
    resources = {"lo": ResourceSpec("lo", "mode")}
    wiring: dict[tuple[str, str], frozenset[Claim]] = {}
    for qid in ("0", "1", "2", "3"):
        resources[f"drive:{qid}"] = ResourceSpec(f"drive:{qid}")
        resources[f"ro:{qid}"] = ResourceSpec(f"ro:{qid}")
        wiring[(qid, "drive")] = frozenset({Claim(f"drive:{qid}"), Claim("lo")})
        wiring[(qid, "readout")] = frozenset({Claim(f"ro:{qid}")})
    return Device("lo-chip", resources, wiring)


def two_step_plan(
    first: str, first_target: str, second: str, second_target: str
) -> CalibrationPlan:
    specs = {
        name: task_spec_from_base_task(REGISTRY[name], mode="qubit") for name in (first, second)
    }
    return (
        PlanBuilder()
        .add_1q("a", [first_target], [TaskCall(first)])
        .add_1q("b", [second_target], [TaskCall(second)])
        .build(specs)
    )


def test_b1_a_quarantine_stops_work_admitted_in_the_same_round():
    backend = FakeBackend()
    runner = Runner(
        lo_device(), backend, REGISTRY, policy=BatchPolicy(), store=seeded_store(q2=5.0)
    )
    summary = runner.run(two_step_plan("Crashing", "0", "CheckFreq", "2"))
    assert "lo" in summary.quarantined_resources
    assert ("run", "CheckFreq", "2") not in backend.events
    engine = runner.engine
    assert engine is not None
    assert engine.status("b:CheckFreq@2") == "ready"


def test_b1_an_input_expiring_during_earlier_work_is_not_measured():
    backend = FakeBackend()
    store = ParamStore()
    store.commit(("2", FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=5.0)
    runner = Runner(
        lo_device(),
        backend,
        REGISTRY,
        policy=BatchPolicy(),
        store=store,
        clock=lambda: 10.0 * len(backend.events),
    )
    runner.run(two_step_plan("CheckFreq", "0", "CheckFreq", "2"), now=0.0)
    assert ("run", "CheckFreq", "0") in backend.events
    assert ("run", "CheckFreq", "2") not in backend.events


class Bounded(CheckFreq):
    name = "Bounded"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.required_database(greater_than=0)
    }


@pytest.mark.parametrize(
    ("seed", "override"), [(None, None), (-1.0, None), (5.0, -3.0)], ids=["none", "neg", "ovr"]
)
def test_b2_effective_inputs_are_validated_before_measuring(seed, override):
    backend = FakeBackend()
    registry = {**REGISTRY, "Bounded": Bounded}
    store = seeded_store() if seed is None else seeded_store(q0=seed)
    runner = Runner(lo_device(), backend, registry, store=store)
    call = TaskCall("Bounded", input={FREQ: override} if override is not None else None)
    summary = runner.run(plan_from_calls(["0"], [call], registry))
    assert summary.failed_ops == ("step:Bounded@0",)
    assert "not started" in summary.errors["step:Bounded@0"]
    assert backend.events == []
    assert summary.final_values.get(("0", FREQ)) == seed


class Aliased(CheckFreq):
    name = "Aliased"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0, parameter_aliases=("freq",)),
        "unused": InputParameterSpec.default_only(default=1.0),
    }


def test_b3_reads_cover_aliases_and_skip_default_only_inputs():
    spec = task_spec_from_base_task(Aliased)
    assert spec.reads == (FREQ, "freq")


def test_b3_an_expired_alias_blocks_the_task_instead_of_leaking_in():
    backend = FakeBackend()
    registry = {**REGISTRY, "Aliased": Aliased}
    store = ParamStore()
    store.commit(("0", "freq"), 9.0, at=0.0, source_op_id="seed", ttl_s=1.0)
    runner = Runner(lo_device(), backend, registry, store=store, clock=lambda: 0.0)
    runner.run(plan_from_calls(["0"], [TaskCall("Aliased")], registry), now=5.0)
    assert backend.events == []


@dataclass(frozen=True)
class MutateStore(BeforeTaskRunHook):
    """A backend hook that changes the calibration value under a running task."""

    store: ParamStore
    seen: list[float] = field(default_factory=list)

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.store.commit((qid, FREQ), 7.0 + len(self.seen), at=0.0, source_op_id="hook")
        self.seen.append(self.store.value((qid, FREQ)))


def test_b3_a_value_replaced_before_measuring_is_never_measured_and_retries_are_bounded():
    store = seeded_store(q0=5.0)
    hook = MutateStore(store)

    class MutatingBackend(FakeBackend):
        capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), hook)

    backend = MutatingBackend()
    runner = Runner(lo_device(), backend, REGISTRY, store=store, clock=lambda: 0.0)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert [e for e in backend.events if e[0] == "run"] == []
    assert hook.seen == [7.0, 8.0, 9.0]
    assert summary.failed_ops == ("step:CheckFreq@0",)
    assert summary.batches_executed == 0
    engine = runner.engine
    assert engine is not None
    assert len(engine.events.of_kind("cancel")) == 3
    assert "inputs kept changing" in summary.errors["step:CheckFreq@0"]


def test_b4_input_overrides_are_never_fused_away():
    backend = FakeBackend()
    runner = make_runner(backend, store=seeded_store(q0=5.0, q1=6.0))
    call = TaskCall("CheckAmplitude", input={FREQ: 9.0})
    plan = plan_from_calls(["0", "1"], [call], REGISTRY)
    assert not any(op.fusable for op in plan.ops)
    summary = runner.run(plan)
    assert all(e[0] != "batch" for e in backend.events)
    assert summary.final_values[("0", "amplitude")] == 0.9
    assert summary.final_values[("1", "amplitude")] == 0.9


class NanAfterAccept(CheckFreq):
    name = "NanAfterAccept"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = self.accept(outputs={FREQ: 6.0})
        result.output_parameters[FREQ].value = math.nan
        return result


class InfString(CheckFreq):
    name = "InfString"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = self.accept(outputs={FREQ: 6.0})
        # Bypass the model's type to plant a string a lenient plugin might produce.
        result.output_parameters[FREQ].__dict__["value"] = "inf"
        return result


class PoorFit(CheckFreq):
    name = "PoorFit"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={FREQ: 6.0}, quality_metrics={"r2": 0.01})


class NoRunResult(CheckFreq):
    name = "NoRunResult"

    @override
    def run(self, backend: BaseBackend, qid: str) -> Any:
        return None


@pytest.mark.parametrize(
    ("task", "reason"),
    [
        (NanAfterAccept, "not finite"),
        (InfString, "parses to a non-finite number"),
        (PoorFit, "at or below the threshold"),
        (NoRunResult, "not RunResult"),
    ],
)
def test_b5_invalid_results_never_reach_the_store(task, reason):
    registry = {**REGISTRY, task.name: task}
    runner = Runner(lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0))
    summary = runner.run(plan_from_calls(["0"], [TaskCall(task.name)], registry))
    assert summary.failed_ops == (f"step:{task.name}@0",)
    assert reason in summary.errors[f"step:{task.name}@0"]
    assert summary.final_values == {("0", FREQ): 5.0}
    assert summary.quarantined_resources == ()


def test_b6_refresh_keeps_a_blind_writer_ordered_on_every_key():
    x, y = ("0", "x"), ("0", "y")
    a = op("a", ["0"], writes=[x, y])
    b = op("b", ["1"], reads=[x], writes=[y])
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit([a, b])
    engine.admit(Batch("ba", (a,)), 0.0)
    engine.finish_hardware("ba", 1.0)
    engine.start_analyses(1.0)
    engine.finish_analyze("a", 1.0, outputs={x: 1.0, y: 1.0})
    assert engine.commit("a", 1.0)
    engine.submit([op("a~r1", ["0"], writes=[x, y])], 2.0, refresh=True)
    c = op("c", ["2"], reads=[y])
    engine.submit([c], 2.0)
    refreshed, reader, late = (engine.state(i) for i in ("a~r1", "b", "c"))
    assert refreshed is not None and reader is not None and late is not None
    assert "b" in refreshed.preds
    assert "a~r1" not in reader.preds
    assert "a~r1" in late.preds
    assert engine.writer_op(y) == refreshed.op
    assert engine.status("b") == "ready"
    assert engine.status("a~r1") == "pending"
    assert engine.status("c") == "pending"


def test_i1_a_reused_runner_keeps_quarantine_and_never_goes_back_in_time():
    backend = FakeBackend()
    runner = Runner(lo_device(), backend, REGISTRY, store=seeded_store(q0=5.0), clock=lambda: 0.0)
    runner.run(plan_from_calls(["0"], [TaskCall("Crashing")], REGISTRY), now=100.0)
    assert "lo" in runner.quarantined
    again = runner.run(plan_from_calls(["1"], [TaskCall("CheckFreq")], REGISTRY), now=0.0)
    assert again.status_counts == {"ready": 1}
    for resource in sorted(runner.quarantined):
        runner.release_quarantine(resource)
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY), now=0.0)
    record = runner.store.current(("0", FREQ))
    assert record is not None
    assert record.valid_from == 100.0
    final = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert final.status_counts == {"committed": 1}
    assert final.batches_executed == 1


@dataclass(frozen=True)
class RecordingHook(BeforeTaskRunHook):
    events: list[tuple[Any, ...]]

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.events.append(("hook", qid))


def test_i2_hooks_run_after_inputs_resolve_and_just_before_measuring():
    events: list[tuple[Any, ...]] = []

    class HookedBackend(FakeBackend):
        capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(), RecordingHook(events))

        def __init__(self) -> None:
            super().__init__()
            self.events = events

    runner = make_runner(HookedBackend(), store=seeded_store(q0=5.0, q1=6.0))
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("CheckAmplitude")], REGISTRY))
    assert summary.status_counts == {"committed": 2}
    assert events == [
        ("resolve", "0"),
        ("resolve", "1"),
        ("hook", "0"),
        ("hook", "1"),
        ("batch", "CheckAmplitude", ("0", "1")),
    ]


class FuseEverything(HardwareProfile):
    @override
    def batch_compatibility_key(self, op: TaskRun) -> str:
        return "all"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (TaskCall("CheckFreq"), TaskCall("CheckFreq")),
        (TaskCall("CheckAmplitude", call_id="a", run={"x": 1}), TaskCall("CheckAmplitude")),
    ],
    ids=["not-fusable", "different-params"],
)
def test_i3_profiles_cannot_relax_fusion_rules(first, second):
    one = plan_from_calls(["0"], [first], REGISTRY, step_id="one").ops[0]
    two = plan_from_calls(["1"], [second], REGISTRY, step_id="two").ops[0]
    engine = Engine(lo_device(), FuseEverything("all", max_batch_size=8))
    engine.submit([one, two])
    reason = engine.can_admit(Batch("both", (one, two), one.mode), 0.0).reason
    assert reason.endswith("not_fusable")


@pytest.mark.parametrize("target", ["3-", "-3", "3-3", "03-3", "q3-q2", "3-2-1", ""])
def test_i4_malformed_couplings_are_rejected(target):
    with pytest.raises(ValueError, match=r"coupling target|empty"):
        TargetId(target)
    with pytest.raises(ValueError, match=r"coupling target|empty"):
        plan_from_calls([target], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)


def test_i4_couplings_keep_their_direction():
    assert TargetId("3-2").qubits == ("3", "2")
    plan = plan_from_calls(["3-2"], [TaskCall("CheckCR")], REGISTRY, is_two_qubit=True)
    assert plan.ops[0].reads == {("3", FREQ), ("2", FREQ)}
