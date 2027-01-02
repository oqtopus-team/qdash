"""Step A review regressions: a result the store refuses never releases dependents, what
is stored is frozen, publication names and planned destinations are unambiguous, and
undeclared or drifted outputs fail loudly."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from qdash.plugin_sdk import (
    OutputParameterSpec,
)
from qdash.workflow.core import Scheduler, TaskCall
from qdash.workflow.core.operation import Batch
from qdash.workflow.core.scheduler import UNSUCCESSFUL
from qdash.workflow.planning import plan_from_calls, task_spec_from_base_task

from .fakes import CW, FREQ, REGISTRY, CheckFreq, Publishing
from .helpers import complete, line_device, op, profile

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BaseTask
    from qdash.workflow.core import TaskRun
    from qdash.workflow.core.operation import ParamKey


X = ("0", "x")


def run(engine: Scheduler, task: TaskRun, outputs: Mapping[ParamKey, Any]) -> None:
    """Admit ``task`` alone and complete it, publishing ``outputs``."""
    batch = Batch(f"b-{task.op_id}", (task,), task.mode)
    engine.admit(batch, 0.0)
    complete(engine, batch, 0.0, {task.op_id: outputs})


def test_b1_a_dependent_of_an_unstored_result_is_skipped_too():
    engine = Scheduler(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X], on_failure="continue")
    engine.submit([writer, op("r", ["0"], reads=[X])])
    run(engine, writer, {X: math.nan})
    assert engine.status("w") == "ambiguous"
    assert "published but not stored" in engine.failure_reason("w")
    assert engine.status("r") == "skipped"
    engine.submit([op("later", ["0"], reads=[X])])
    assert engine.status("later") == "skipped"
    assert engine.drain_unsuccessful() == ["w", "r", "later"]
    assert set(engine.counts()) <= UNSUCCESSFUL
    # An ordinary continue failure still lets later work run.
    plain = Scheduler(line_device(2, mux_size=1), profile())
    measured = op("w", ["0"], writes=[X], on_failure="continue")
    plain.submit([measured])
    batch = Batch("b", (measured,), measured.mode)
    plain.admit(batch, 0.0)
    complete(plain, batch, 0.0, failed=["w"])
    plain.submit([op("r", ["0"], reads=[X])])
    assert plain.status("r") == "ready"


@pytest.mark.parametrize("bad", [True, math.nan, math.inf])
def test_b2_values_the_store_refuses_store_nothing(bad):
    engine = Scheduler(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X])
    engine.submit([writer])
    run(engine, writer, {X: bad})
    assert engine.status("w") == "ambiguous"
    assert engine.store.keys() == ()


def test_b2_a_published_value_is_stored_frozen():
    engine = Scheduler(line_device(2, mux_size=1), profile())
    writer = op("w", ["0"], writes=[X])
    engine.submit([writer])
    source = [1.0, 2.0]
    run(engine, writer, {X: source})
    source.append(99.0)
    stored = engine.store.current(X)
    assert stored is not None and stored.value == (1.0, 2.0)
    assert engine.outputs("w") == {X: (1.0, 2.0)}
    with pytest.raises((TypeError, AttributeError)):
        stored.value.append(3.0)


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
    monkeypatch.setattr(
        "qdash.workflow.planning.lowering.output_refs", lambda cls, name: ("shift",)
    )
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


def test_i4_planned_destinations_are_part_of_the_op():
    (planned,) = plan_from_calls(["0"], [TaskCall("Publishing")], {"Publishing": Publishing}).ops
    assert planned.output_writes == ((FREQ, (("0", FREQ), ("0", CW))),)
    assert planned.to_json()["output_writes"] == [[FREQ, [("0", FREQ), ("0", CW)]]]
    with pytest.raises(ValueError, match="output writes must be declared writes"):
        op("bad", ["0"], writes=[X], output_writes=(("x", (("0", "y"),)),))
