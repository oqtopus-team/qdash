"""Step A review regressions: unpersisted results never release dependents, persistence
sees exactly what is stored, publication names are unambiguous, result IDs are unique, and
undeclared or drifted outputs fail loudly."""

from __future__ import annotations

import dataclasses
import math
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
from qdash.workflow.v2 import (
    CalibrationPlan,
    Engine,
    ParamStore,
    TaskCall,
    plan_from_calls,
    task_spec_from_base_task,
)
from qdash.workflow.v2.model import Batch

from .test_publication_and_commit_sink import Sink, runner_for
from .test_runner import FREQ, REGISTRY, CheckFreq, seeded_store
from .v2_helpers import line_device, op, profile

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BaseTask
    from qdash.workflow.v2 import TaskRun
    from qdash.workflow.v2.model import ParamKey

X = ("0", "x")


def to_commit(engine: Engine, task: TaskRun, outputs: Mapping[ParamKey, Any]) -> None:
    """Drive ``task`` through hardware and analysis, up to its commit."""
    batch = Batch(f"b-{task.op_id}", (task,), task.mode)
    engine.admit(batch, 0.0)
    engine.finish_hardware(batch.batch_id, 0.0)
    (started,) = engine.start_analyses(0.0)
    assert started.op_id == task.op_id
    engine.finish_analyze(task.op_id, 0.0, outputs=outputs)


def failing_persist(values: Mapping[ParamKey, Any]) -> None:
    raise ConnectionError("history database is down")


def test_b1_an_unpersisted_continue_op_blocks_its_dependents():
    store = seeded_store(q0=5.0)
    sink = Sink(store, fail=lambda task: task.call_id == "first")
    runner = runner_for(REGISTRY, store=store, commit_sink=sink)
    calls = [
        TaskCall("CheckFreq", call_id="first", run={"detuning": 1.0}, on_failure="continue"),
        TaskCall("CheckFreq", call_id="second"),
    ]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    engine = runner.engine
    assert engine is not None
    assert engine.status("step:first@0") == "failed"
    assert engine.status("step:second@0") == "blocked"
    assert summary.final_values[("0", FREQ)] == 5.0
    assert [c["op"] for c in sink.calls] == ["step:first@0"]


def test_b1_a_dependent_submitted_later_is_blocked_too():
    engine = Engine(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X], on_failure="continue")
    engine.submit([writer])
    to_commit(engine, writer, {X: 1.0})
    assert not engine.commit("w", 0.0, persist=failing_persist)
    assert engine.status("w") == "failed"
    engine.submit([op("r", ["0"], reads=[X])])
    assert engine.status("r") == "blocked"
    # An ordinary continue failure still lets later work run.
    plain = Engine(line_device(2, mux_size=1), profile())
    measured = op("w", ["0"], writes=[X], on_failure="continue")
    plain.submit([measured])
    batch = Batch("b", (measured,), measured.mode)
    plain.admit(batch, 0.0)
    plain.finish_hardware(batch.batch_id, 0.0, failed=["w"])
    plain.submit([op("r", ["0"], reads=[X])])
    assert plain.status("r") == "ready"


@pytest.mark.parametrize("bad", [True, math.nan, math.inf])
def test_b2_values_the_store_refuses_are_never_persisted(bad):
    engine = Engine(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X])
    engine.submit([writer])
    to_commit(engine, writer, {X: bad})
    calls: list[Mapping[ParamKey, Any]] = []
    with pytest.raises(ValueError, match="value of"):
        engine.commit("w", 0.0, persist=calls.append)
    assert calls == []
    assert engine.status("w") == "awaiting_commit"
    assert engine.store.keys() == ()


def test_b2_persistence_cannot_change_what_is_stored():
    engine = Engine(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X])
    engine.submit([writer])
    source = [1.0, 2.0]
    to_commit(engine, writer, {X: source})
    seen: list[Any] = []

    def meddling(values: Mapping[ParamKey, Any]) -> None:
        seen.append(values[X])
        source.append(99.0)
        with pytest.raises((TypeError, AttributeError)):
            values[X].append(3.0)
        with pytest.raises(TypeError):
            values[X] = [0.0]  # ty: ignore[invalid-assignment]

    assert engine.commit("w", 0.0, persist=meddling)
    stored = engine.store.current(X)
    assert stored is not None and stored.value == (1.0, 2.0)
    assert seen == [stored.value]


def test_b2_prepare_changes_nothing_and_apply_refuses_a_moved_store():
    store = ParamStore()
    prepared = store.prepare_commit_many({X: 1.0}, at=0.0, source_op_id="a")
    assert store.keys() == () and store.next_commit_id == 1
    store.commit(X, 2.0, at=0.0, source_op_id="b")
    with pytest.raises(ValueError, match="older store"):
        store.apply_commit(prepared)
    assert store.value(X) == 2.0
    fresh = store.prepare_commit_many({X: 3.0}, at=1.0, source_op_id="c", task_id="t")
    records, _ = store.apply_commit(fresh)
    assert records[X].task_id == "t" and store.value(X) == 3.0


def spec_task(name: str, outputs: Mapping[str, OutputParameterSpec]) -> type[BaseTask]:
    class Declared(CheckFreq):
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs

    Declared.name = name
    return Declared


@pytest.mark.parametrize(
    ("outputs", "match"),
    [
        ({"shift": OutputParameterSpec(publish_targets=("control.shift",))}, "cannot contain"),
        ({"shift": OutputParameterSpec(publish_targets=("  ",))}, "empty parameter name"),
        ({"control.shift": OutputParameterSpec()}, "cannot contain"),
        (
            {
                "a": OutputParameterSpec(publish_targets=("shift",)),
                "b": OutputParameterSpec(qid_role="control", publish_targets=("shift",)),
            },
            "Multiple outputs publish to 'shift'",
        ),
    ],
)
def test_b3_ambiguous_publication_names_are_refused(outputs, match):
    with pytest.raises(ValueError, match=match):
        task_spec_from_base_task(spec_task("Ambiguous", outputs))


def test_b3_outputs_resolving_to_one_key_are_refused(monkeypatch: pytest.MonkeyPatch):
    task = spec_task("Aliased", {FREQ: OutputParameterSpec(), "other": OutputParameterSpec()})
    monkeypatch.setattr("qdash.workflow.v2.adapter.output_refs", lambda cls, name: ("shift",))
    with pytest.raises(ValueError, match="resolve to the same parameter"):
        task_spec_from_base_task(task)


class TwoOutputs(CheckFreq):
    name = "TwoOutputs"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(),
        "other": OutputParameterSpec(),
    }

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={FREQ: run_result.raw_result, "other": 1.0})


def test_b3_the_runner_refuses_outputs_resolving_to_one_key(monkeypatch: pytest.MonkeyPatch):
    registry = {**REGISTRY, "TwoOutputs": TwoOutputs}
    runner = runner_for(registry)
    (planned,) = plan_from_calls(["0"], [TaskCall("TwoOutputs")], registry).ops
    shift = frozenset({("0", "shift")})
    task = dataclasses.replace(planned, writes=shift, optional_writes=shift, output_writes=())
    monkeypatch.setattr("qdash.workflow.v2.runner.output_refs", lambda cls, name: ("shift",))
    summary = runner.run(CalibrationPlan("p", (task,), {task.op_id: frozenset()}, "digest"))
    assert summary.status_counts == {"failed": 1}
    assert "both resolve to ('0', 'shift')" in summary.errors[task.op_id]
    assert runner.store.value(("0", "shift")) is None


def test_i1_repeated_probes_get_distinct_ids_and_keep_provenance():
    store = seeded_store(q0=5.0)
    sink = Sink(store, fail=lambda task: False)
    runner = runner_for(REGISTRY, store=store, commit_sink=sink)
    probe = [TaskCall("CheckFreq", update_params=False)]
    for _ in range(3):
        runner.run(plan_from_calls(["0"], probe, REGISTRY))
    ids = [c["task_id"] for c in sink.calls]
    assert len(set(ids)) == 3
    assert set(runner.task_results) == set(ids)
    assert all(runner.task_result(i) is not None for i in ids)


def test_i1_a_repeated_factory_id_fails_before_persistence():
    store = seeded_store(q0=5.0, q1=6.0)
    sink = Sink(store, fail=lambda task: False)
    runner = runner_for(REGISTRY, store=store, commit_sink=sink, task_id_factory=lambda: "dup")
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.status_counts == {"committed": 1, "failed": 1}
    (failed,) = summary.failed_ops
    assert "already names an earlier result" in summary.errors[failed]
    (first,) = sink.calls
    kept = runner.task_result("dup")
    assert kept is not None and kept["input_parameters"] == first["inputs"]
    assert first["op"] != failed
    assert [r.source_op_id for r in runner.store.history((failed[-1], FREQ))] == ["seed"]


def test_i2_one_output_publishing_a_name_twice_is_refused():
    task = spec_task("Twice", {FREQ: OutputParameterSpec(publish_targets=("a", "a", "b"))})
    with pytest.raises(ValueError, match="Multiple outputs publish to 'a'"):
        task_spec_from_base_task(task)


def test_i2_the_runner_refuses_a_repeated_name_at_acceptance(monkeypatch: pytest.MonkeyPatch):
    registry = {**REGISTRY, "TwoOutputs": TwoOutputs}
    runner = runner_for(registry)
    plan = plan_from_calls(["0"], [TaskCall("TwoOutputs")], registry)
    repeated = {
        FREQ: OutputParameterSpec(publish_targets=(FREQ, FREQ)),
        "other": OutputParameterSpec(),
    }
    monkeypatch.setattr(TwoOutputs, "output_spec", repeated)
    summary = runner.run(plan)
    assert "Multiple outputs publish to 'qubit_frequency'" in summary.errors["step:TwoOutputs@0"]


class ReturnsExtra(CheckFreq):
    """Returns an output its spec does not declare, bypassing ``accept``'s own check."""

    name = "ReturnsExtra"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return PostProcessResult(
            output_parameters={
                FREQ: OutputParameterModel(value=run_result.raw_result),
                "extra": OutputParameterModel(value=0.25),
            }
        )


@pytest.mark.parametrize("update_params", [False, True])
def test_i3_an_undeclared_output_is_measured_only_or_refused(update_params):
    registry = {**REGISTRY, "ReturnsExtra": ReturnsExtra}
    runner = runner_for(registry)
    call = TaskCall("ReturnsExtra", update_params=update_params)
    summary = runner.run(plan_from_calls(["0"], [call], registry))
    assert runner.store.value(("0", FREQ)) == 5.0
    assert runner.store.value(("0", "extra")) is None
    if not update_params:
        assert summary.status_counts == {"committed": 1}
        assert summary.measured["step:ReturnsExtra@0"] == {FREQ: 5.0, "extra": 0.25}
        return
    assert summary.status_counts == {"failed": 1}
    error = summary.errors["step:ReturnsExtra@0"]
    assert "does not declare" in error and "KeyError" not in error


def test_i4_a_declaration_changed_after_planning_fails_instead_of_dropping_writes(
    monkeypatch: pytest.MonkeyPatch,
):
    registry = {**REGISTRY, "TwoOutputs": TwoOutputs}
    runner = runner_for(registry)
    plan = plan_from_calls(["0"], [TaskCall("TwoOutputs")], registry)
    drifted = {
        FREQ: OutputParameterSpec(publish_targets=("renamed",)),
        "other": OutputParameterSpec(),
    }
    monkeypatch.setattr(TwoOutputs, "output_spec", drifted)
    summary = runner.run(plan)
    assert summary.status_counts == {"failed": 1}
    assert "rebuild the plan" in summary.errors["step:TwoOutputs@0"]
    assert runner.store.value(("0", FREQ)) == 5.0
    assert runner.store.value(("0", "renamed")) is None


def test_i4_a_measurement_only_op_cannot_declare_writes():
    with pytest.raises(ValueError, match="measurement-only"):
        op("probe", ["0"], writes=[X], update_params=False)
    (probe,) = plan_from_calls(["0"], [TaskCall("CheckFreq", update_params=False)], REGISTRY).ops
    assert probe.update_params is False and probe.writes == frozenset()
