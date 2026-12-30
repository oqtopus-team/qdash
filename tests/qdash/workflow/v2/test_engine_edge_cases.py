"""Edge cases of dependency refresh, fusion rules, coupling validation, and store values."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
)
from qdash.workflow.v2 import (
    BatchPolicy,
    Device,
    Engine,
    HardwareProfile,
    ParamStore,
    TargetId,
    TaskCall,
    TaskRun,
    plan_from_calls,
    task_id_of,
    task_spec_from_base_task,
)
from qdash.workflow.v2.model import Batch, Claim, ResourceSpec

from .fakes import (
    FREQ,
    REGISTRY,
    CheckFreq,
    FakeBackend,
)
from .v2_helpers import line_device, op

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.v2 import Context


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


class Aliased(CheckFreq):
    name = "Aliased"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0, parameter_aliases=("freq",)),
        "unused": InputParameterSpec.default_only(default=1.0),
    }


def test_b3_reads_cover_aliases_and_skip_default_only_inputs():
    spec = task_spec_from_base_task(Aliased)
    assert spec.reads == (FREQ, "freq")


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


def test_different_call_ids_never_fuse():
    one = plan_from_calls(["0"], [TaskCall("CheckAmplitude", call_id="a")], REGISTRY).ops[0]
    two = plan_from_calls(["1"], [TaskCall("CheckAmplitude", call_id="b")], REGISTRY).ops[0]
    engine = Engine(lo_device(), FuseEverything("all", max_batch_size=8))
    engine.submit([one, two])
    assert engine.can_admit(Batch("both", (one, two), one.mode), 0.0).reason.endswith("not_fusable")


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


def seeded_chain() -> ParamStore:
    store = ParamStore()
    store.commit(("0", "x"), 5.0, at=0.0, source_op_id="w")
    store.commit(("0", "z"), 1.0, at=0.0, source_op_id="p", dependency_versions={("0", "x"): 1})
    return store


@pytest.mark.parametrize(
    "bad",
    [
        10**400,
        math.nan,
        math.inf,
        True,
        np.bool_(True),
        Decimal("NaN"),
        3 + 4j,
        np.complex64(1 + 1j),
        np.float32("nan"),
        "inf",
        {"trace": [1.0, math.nan]},
        np.array([1.0, np.inf]),
        np.array([True]),
    ],
    ids=[
        "huge-int",
        "nan",
        "inf",
        "bool",
        "np-bool",
        "decimal-nan",
        "complex",
        "np-complex",
        "np-nan",
        "inf-string",
        "nested-nan",
        "array-inf",
        "bool-array",
    ],
)
def test_b2_invalid_values_leave_the_store_untouched(bad):
    store = seeded_chain()
    before = {key: store.history(key) for key in store.values()}
    with pytest.raises(ValueError, match="value of"):
        store.commit_many(
            {("0", "a"): 1.0, ("0", "x"): bad},
            at=1.0,
            source_op_id="op",
            tolerance=0.1,
        )
    assert {key: store.history(key) for key in store.values()} == before
    assert store.is_valid(("0", "z"), 2.0)
    assert store.current(("0", "a")) is None
    record, _ = store.commit(("0", "a"), 1.0, at=1.0, source_op_id="next")
    assert record.commit_id == 3


def test_b2_finite_and_structured_values_are_accepted():
    store = ParamStore()
    for value in (
        np.float32(1.5),
        Decimal("2.5"),
        "a label",
        {"trace": [1.0, 2.0], "unit": "GHz"},
        np.array([1.0, 2.0]),
    ):
        store.commit(("0", "v"), value, at=0.0, source_op_id="op")
    assert store.version(("0", "v")) == 5


class Colliding(CheckFreq):
    name = "Colliding"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(publish_targets=("shared",)),
        "other": OutputParameterSpec(qid_role="control", publish_targets=("shared",)),
    }


def test_two_outputs_publishing_one_name_are_refused():
    with pytest.raises(ValueError, match="Multiple outputs publish to 'shared'"):
        task_spec_from_base_task(Colliding)


def test_b3_every_commit_gets_its_own_id_even_at_the_same_time():
    store = ParamStore()
    records, _ = store.commit_many({("0", "a"): 1.0, ("0", "b"): 2.0}, at=0.0, source_op_id="op")
    again, _ = store.commit_many({("0", "a"): 1.0, ("0", "b"): 2.0}, at=0.0, source_op_id="op")
    assert records[("0", "a")].commit_id == records[("0", "b")].commit_id == 1
    assert again[("0", "a")].commit_id == again[("0", "b")].commit_id == 2
    assert task_id_of(records[("0", "a")]) != task_id_of(again[("0", "a")])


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


def test_b4_input_overrides_make_ops_unfusable():
    call = TaskCall("CheckAmplitude", input={FREQ: 9.0})
    plan = plan_from_calls(["0", "1"], [call], REGISTRY)
    assert not any(op.fusable for op in plan.ops)
