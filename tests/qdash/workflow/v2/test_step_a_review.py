"""Step A review regressions: unpersisted results never release dependents, persistence
sees exactly what is stored, publication names are unambiguous, result IDs are unique, and
undeclared or drifted outputs fail loudly."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from qdash.plugin_sdk import (
    OutputParameterSpec,
)
from qdash.workflow.v2 import (
    Engine,
    ParamStore,
    TaskCall,
    plan_from_calls,
    task_spec_from_base_task,
)
from qdash.workflow.v2.model import Batch

from .fakes import FREQ, REGISTRY, CheckFreq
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


def test_i2_one_output_publishing_a_name_twice_is_refused():
    task = spec_task("Twice", {FREQ: OutputParameterSpec(publish_targets=("a", "a", "b"))})
    with pytest.raises(ValueError, match="Multiple outputs publish to 'a'"):
        task_spec_from_base_task(task)


def test_i4_a_measurement_only_op_cannot_declare_writes():
    with pytest.raises(ValueError, match="measurement-only"):
        op("probe", ["0"], writes=[X], update_params=False)
    (probe,) = plan_from_calls(["0"], [TaskCall("CheckFreq", update_params=False)], REGISTRY).ops
    assert probe.update_params is False and probe.writes == frozenset()
