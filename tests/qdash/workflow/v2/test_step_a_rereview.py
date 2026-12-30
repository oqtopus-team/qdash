"""Step A re-review regressions: a commit prepared against a store that changed is never
published, planned per-output destinations are enforced exactly, task IDs never reuse a
stored one, and undeclared outputs are refused even without a value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    OutputParameterModel,
    OutputParameterSpec,
    PostProcessResult,
    RunResult,
)
from qdash.workflow.v2 import Engine, ParamStore, TaskCall, plan_from_calls, task_id_of
from qdash.workflow.v2.engine import UNSUCCESSFUL

from .test_publication_and_commit_sink import (
    CW,
    ChecksProvenance,
    CountingProvider,
    Publishing,
    Sink,
    provenance,
    runner_for,
)
from .test_runner import FREQ, REGISTRY, CheckFreq, seeded_store
from .test_step_a_review import X, to_commit
from .v2_helpers import line_device, op, profile

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseTask
    from qdash.plugin_sdk.backend import TaskResultParameters
    from qdash.workflow.v2 import TaskRun
    from qdash.workflow.v2.model import ParamKey

DEP = ("0", "dep")


def test_b2_every_change_moves_the_store_revision():
    store = ParamStore()
    assert store.revision == 0
    store.commit(DEP, 1.0, at=0.0, source_op_id="a")
    store.commit(X, 2.0, at=0.0, source_op_id="b", dependency_versions={DEP: 1})
    assert store.revision == 2
    assert store.invalidate(DEP, "drift") == (DEP, X)
    assert store.revision == 4
    assert store.invalidate(DEP, "again") == ()
    assert store.revision == 4


def test_b2_an_invalidation_after_prepare_voids_the_commit():
    store = ParamStore()
    store.commit(DEP, 1.0, at=0.0, source_op_id="seed")
    prepared = store.prepare_commit_many(
        {X: 2.0}, at=1.0, source_op_id="w", dependency_versions={DEP: 1}
    )
    store.invalidate(DEP, "bad")
    revision = store.revision
    with pytest.raises(ValueError, match="older store"):
        store.apply_commit(prepared)
    assert store.value(X) is None and store.revision == revision
    assert store.next_commit_id == 2


def meddling_engine(
    meddle: Callable[[ParamStore], object],
) -> tuple[Engine, list[Mapping[ParamKey, Any]]]:
    store = ParamStore()
    store.commit(DEP, 1.0, at=-1.0, source_op_id="seed")
    engine = Engine(line_device(2, mux_size=1), profile(), store=store)
    writer = op("w", ["0"], reads=[DEP], writes=[X], on_failure="continue")
    engine.submit([writer, op("r", ["0"], reads=[X])])
    to_commit(engine, writer, {X: 2.0})
    persisted: list[Mapping[ParamKey, Any]] = []

    def persist(values: Mapping[ParamKey, Any]) -> None:
        persisted.append(dict(values))
        meddle(store)

    assert not engine.commit("w", 0.0, persist=persist)
    return engine, persisted


@pytest.mark.parametrize(
    "meddle",
    [
        lambda store: store.invalidate(DEP, "bad"),
        lambda store: store.commit(("1", "y"), 0.0, at=0.0, source_op_id="intruder"),
    ],
    ids=["invalidates", "writes"],
)
def test_b2_a_store_change_during_persist_ends_ambiguous_never_retried(meddle):
    engine, persisted = meddling_engine(meddle)
    assert persisted == [{X: 2.0}]
    assert engine.status("w") == "ambiguous"
    assert "persisted but not stored" in engine.failure_reason("w")
    assert engine.status("r") == "blocked"
    assert engine.store.value(X) is None
    with pytest.raises(ValueError, match="not awaiting commit"):
        engine.commit("w", 0.0, persist=persisted.append)
    assert len(persisted) == 1
    assert engine.drain_unsuccessful() == ["w", "r"]
    assert set(engine.counts()) <= UNSUCCESSFUL


class MeddlingSink(Sink):
    """Persists, then changes the store it was given, as a buggy sink might."""

    @override
    def persist_commit(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        *,
        task_id: str,
        task_result: TaskResultParameters,
        now: float,
    ) -> None:
        super().persist_commit(
            op, target, result, committed, task_id=task_id, task_result=task_result, now=now
        )
        self.store.commit(("3", "unrelated"), 0.0, at=now, source_op_id="intruder")


def test_b2_the_runner_reports_a_persisted_but_unstored_result_as_ambiguous():
    store = seeded_store(q0=5.0)
    sink = MeddlingSink(store, fail=lambda task: False)
    runner = runner_for(REGISTRY, store=store, commit_sink=sink)
    calls = [TaskCall("CheckFreq", run={"detuning": 1.0}), TaskCall("CheckFreq", call_id="next")]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    assert summary.status_counts == {"ambiguous": 1, "blocked": 1}
    assert len(sink.calls) == 1
    assert "persisted but not stored" in summary.errors["step:CheckFreq@0"]
    assert summary.final_values[("0", FREQ)] == 5.0


class Swappable(CheckFreq):
    name = "Swappable"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "a": OutputParameterSpec(publish_targets=("x",)),
        "b": OutputParameterSpec(publish_targets=("y",)),
    }

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"a": 1.0, "b": 2.0})


class OneOfTwo(CheckFreq):
    name = "OneOfTwo"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(),
        "other": OutputParameterSpec(),
    }


DRIFTS: dict[str, tuple[type[BaseTask], dict[str, OutputParameterSpec]]] = {
    "removed alias": (Publishing, {FREQ: OutputParameterSpec(publish_targets=(FREQ,))}),
    "swapped targets": (
        Swappable,
        {
            "a": OutputParameterSpec(publish_targets=("y",)),
            "b": OutputParameterSpec(publish_targets=("x",)),
        },
    ),
}


@pytest.mark.parametrize("drift", sorted(DRIFTS))
def test_i4_a_destination_changed_after_planning_fails(drift, monkeypatch: pytest.MonkeyPatch):
    task, changed = DRIFTS[drift]
    registry = {**REGISTRY, task.name: task}
    sink = Sink(seeded_store(), fail=lambda _op: False)
    runner = runner_for(registry, commit_sink=sink)
    plan = plan_from_calls(["0"], [TaskCall(task.name)], registry)
    assert plan.ops[0].output_writes
    monkeypatch.setattr(task, "output_spec", changed)
    summary = runner.run(plan)
    op_id = f"step:{task.name}@0"
    assert summary.status_counts == {"failed": 1}
    assert "rebuild the plan" in summary.errors[op_id]
    assert sink.calls == []
    assert summary.final_values == {("0", FREQ): 5.0, ("1", FREQ): 6.0}


def test_i4_planned_destinations_are_part_of_the_op():
    (planned,) = plan_from_calls(["0"], [TaskCall("Publishing")], {"Publishing": Publishing}).ops
    assert planned.output_writes == ((FREQ, (("0", FREQ), ("0", CW))),)
    assert planned.to_json()["output_writes"] == [[FREQ, [("0", FREQ), ("0", CW)]]]
    with pytest.raises(ValueError, match="output writes must be declared writes"):
        op("bad", ["0"], writes=[X], output_writes=(("x", (("0", "y"),)),))


def test_i4_an_omitted_optional_output_still_commits():
    registry = {**REGISTRY, "OneOfTwo": OneOfTwo}
    runner = runner_for(registry)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("OneOfTwo")], registry))
    assert summary.status_counts == {"committed": 1}
    assert runner.store.value(("0", "other")) is None


def test_i1_a_factory_id_already_stored_is_refused_before_persistence():
    store = seeded_store(q0=5.0)
    store.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="db", task_id="db-existing")
    external = CountingProvider({"db-existing": provenance(7)})
    sink = Sink(store, fail=lambda _op: False)
    runner = runner_for(
        REGISTRY,
        store=store,
        commit_sink=sink,
        task_result_provider=external,
        task_id_factory=lambda: "db-existing",
    )
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.status_counts == {"failed": 1}
    assert (
        "already names an earlier result or a stored value" in (summary.errors["step:CheckFreq@0"])
    )
    assert sink.calls == []
    assert runner.task_result("db-existing") == provenance(7)
    record = store.current(("1", FREQ))
    assert record is not None and record.task_id == "db-existing"
    assert store.value(("0", FREQ)) == 5.0


def test_i1_default_ids_skip_ids_the_store_holds():
    store = seeded_store(q0=5.0)
    store.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="db", task_id="step:CheckFreq@0#m1")
    assert store.has_task_id("step:CheckFreq@0#m1") and not store.has_task_id("other")
    runner = runner_for(REGISTRY, store=store)
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    record = store.current(("0", FREQ))
    assert record is not None and record.task_id == "step:CheckFreq@0#m2"


def test_i1_a_derived_id_is_reserved_even_after_pruning():
    pruned = ParamStore(max_history_per_key=1)
    seeded, _ = pruned.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="seed")
    assert seeded.task_id == "" and task_id_of(seeded) == "seed#1"
    assert pruned.has_task_id("seed#1")
    pruned.commit(("1", FREQ), 7.0, at=0.0, source_op_id="later")
    assert pruned.record(("1", FREQ), 1) is None
    assert pruned.has_task_id("seed#1") and pruned.has_task_id("later#2")


def test_i1_a_factory_id_equal_to_a_derived_id_is_refused():
    store = ParamStore()
    store.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="seed")
    store.commit(("0", FREQ), 5.0, at=-1.0, source_op_id="db", task_id="db-0")
    external = CountingProvider({"seed#1": provenance(7)})
    sink = Sink(store, fail=lambda _op: False)
    registry = {**REGISTRY, "ChecksProvenance": ChecksProvenance}
    runner = runner_for(
        registry,
        store=store,
        commit_sink=sink,
        task_result_provider=external,
        task_id_factory=lambda: "seed#1",
    )
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], registry))
    assert summary.status_counts == {"failed": 1}
    assert (
        "already names an earlier result or a stored value" in (summary.errors["step:CheckFreq@0"])
    )
    assert sink.calls == []
    assert store.value(("0", FREQ)) == 5.0
    ChecksProvenance.seen.clear()
    runner.run(plan_from_calls(["1"], [TaskCall("ChecksProvenance")], registry))
    assert ChecksProvenance.seen == [provenance(7)]
    assert runner.task_result("seed#1") == provenance(7)


def test_i1_a_pruned_record_keeps_its_id_reserved():
    store = ParamStore(max_history_per_key=1)
    store.commit(X, 1.0, at=0.0, source_op_id="a", task_id="old")
    store.commit(X, 2.0, at=1.0, source_op_id="b", task_id="new")
    assert [r.task_id for r in store.history(X)] == ["new"]
    assert store.has_task_id("old")


class ReturnsEmptyExtra(CheckFreq):
    """Returns an undeclared output with no value, bypassing ``accept``'s own check."""

    name = "ReturnsEmptyExtra"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(
            output_parameters={
                FREQ: OutputParameterModel(value=run_result.raw_result),
                "extra": OutputParameterModel(value=None),
            }
        )


@pytest.mark.parametrize("update_params", [True, False])
def test_i3_an_undeclared_output_without_a_value_is_still_checked(update_params):
    registry = {**REGISTRY, "ReturnsEmptyExtra": ReturnsEmptyExtra}
    sink = Sink(seeded_store(), fail=lambda _op: False)
    runner = runner_for(registry, commit_sink=sink)
    call = TaskCall("ReturnsEmptyExtra", update_params=update_params)
    summary = runner.run(plan_from_calls(["0"], [call], registry))
    op_id = "step:ReturnsEmptyExtra@0"
    assert runner.store.value(("0", FREQ)) == 5.0
    if update_params:
        assert summary.status_counts == {"failed": 1}
        assert "does not declare" in summary.errors[op_id]
        assert sink.calls == []
        return
    assert summary.status_counts == {"committed": 1}
    assert summary.measured[op_id] == {FREQ: 5.0}
    assert len(sink.calls) == 1 and sink.calls[0]["committed"] == {}
