"""Conditions decided from what this run measured: gates as pure values, without a scheduler."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.core.conditions import (
    DELEGATED,
    MISSING,
    ConditionGate,
    GateDecision,
    PlannedFilter,
    evaluate_gate,
    normalize_metric_value,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


def status_gate(*op_ids: str, after: str | None = None) -> ConditionGate:
    return ConditionGate("f@0", "f", "0", "status", op_ids, after_op_id=after)


def metric_gate(*op_ids: str, threshold: float = 10.0) -> ConditionGate:
    """Reads ``t1`` from the last of ``op_ids``."""
    return ConditionGate(
        "f@0",
        "f",
        "0",
        "metric",
        op_ids,
        metric="t1",
        threshold=threshold,
        metric_op_id=op_ids[-1] if op_ids else None,
        metric_outputs=("t1",),
    )


def decide(
    gate: ConditionGate,
    outcomes: Mapping[str, str],
    outputs: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[str, str]:
    decision = evaluate_gate(gate, outcomes, outputs or {})
    assert (decision.gate_id, decision.filter_id, decision.target) == ("f@0", "f", "0")
    return decision.state, decision.reason


@pytest.mark.parametrize("unfinished", [None, "pending", "ready", "running"])
def test_a_gate_is_pending_until_everything_it_reads_ended(unfinished: str | None) -> None:
    outcomes = {"a": "succeeded"} | ({} if unfinished is None else {"b": unfinished})

    assert decide(status_gate("a", "b"), outcomes) == ("pending", "")
    # One that already failed does not decide it early: the call after it may still run.
    assert decide(status_gate("a", "b"), {**outcomes, "a": "failed"}) == ("pending", "")
    assert decide(status_gate("a", after="b"), outcomes) == ("pending", "")


def test_a_status_gate_needs_every_op_it_reads_to_succeed() -> None:
    gate = status_gate("a", "b")

    assert decide(gate, {"a": "succeeded", "b": "succeeded"}) == ("eligible", "")
    for status in ("failed", "skipped", "ambiguous", MISSING):
        assert decide(gate, {"a": "succeeded", "b": status}) == ("excluded", f"b {status}")
    assert decide(gate, {"a": "failed", "b": "skipped"}) == ("excluded", "a failed")


def test_a_barrier_is_waited_for_however_it_ended() -> None:
    for status in ("succeeded", "skipped", "failed"):
        gate = status_gate("a", after="barrier:1")
        assert decide(gate, {"a": "succeeded", "barrier:1": status}) == ("eligible", "")


def test_a_target_the_step_never_ran_on_has_no_result() -> None:
    no_result = ("excluded", "no result for target")

    assert decide(status_gate(), {}) == no_result
    assert decide(metric_gate(), {}) == no_result
    assert decide(status_gate("a", "b"), {"a": MISSING, "b": MISSING}) == no_result


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12.5, ("eligible", "")),
        # The threshold itself passes, and a measured zero is a value.
        (10, ("eligible", "")),
        (0, ("excluded", "metric t1 = 0.0 < threshold 10.0")),
        ({"value": 11.0, "unit": "us"}, ("eligible", "")),
        (SimpleNamespace(value=9.5), ("excluded", "metric t1 = 9.5 < threshold 10.0")),
        ("12", ("eligible", "")),
        (None, ("excluded", "missing metric t1")),
        ({"value": None}, ("excluded", "missing metric t1")),
        (SimpleNamespace(value=None), ("excluded", "missing metric t1")),
    ],
)
def test_a_metric_gate_compares_the_measured_value(value: Any, expected: tuple[str, str]) -> None:
    assert decide(metric_gate("a"), {"a": "succeeded"}, {"a": {"t1": value}}) == expected


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, True, "nan", "fast", [1.0]])
def test_a_value_that_is_no_measurement_never_passes(value: Any) -> None:
    for raw in (value, {"value": value}):
        state, reason = decide(metric_gate("a"), {"a": "succeeded"}, {"a": {"t1": raw}})
        assert state == "excluded"
        assert reason.startswith("metric t1 is ")


def test_a_metric_is_read_from_its_own_op_and_no_other_stands_in() -> None:
    outcomes = {"a": "succeeded", "b": "succeeded", "c": "succeeded"}
    gate = replace(metric_gate("a", "b", "c"), metric_op_id="b")
    missing = ("excluded", "missing metric t1")

    assert decide(gate, outcomes, {"a": {"t1": 5.0}, "b": {"t1": 50.0}, "c": {"t1": 5.0}}) == (
        "eligible",
        "",
    )
    assert decide(gate, outcomes, {"a": {"t1": 50.0}, "b": {}, "c": {"t1": 50.0}}) == missing
    assert decide(gate, outcomes, {}) == missing
    assert decide(replace(gate, metric_op_id=None), outcomes, {"b": {"t1": 50.0}}) == missing
    with pytest.raises(ValueError, match="metric is read from 'd', not one of the ops"):
        replace(gate, metric_op_id="d")


def test_a_metric_is_the_first_of_its_outputs_that_has_a_value() -> None:
    gate = replace(metric_gate("a"), metric_outputs=("t1", "rough_t1"))

    def state(**outputs: Any) -> str:
        return decide(gate, {"a": "succeeded"}, {"a": outputs})[0]

    assert state(rough_t1=50.0) == "eligible"
    assert state(t1={"value": None}, rough_t1=50.0) == "eligible"
    # A measured zero is a value: the rough one does not replace it.
    assert state(t1=0, rough_t1=50.0) == "excluded"


def test_an_op_another_target_ran_passes_a_whole_step_but_not_its_call_alone() -> None:
    outcomes = {"shared": DELEGATED, "own": "succeeded"}
    step = status_gate("shared", "own")

    assert decide(step, outcomes) == ("eligible", "")
    assert decide(step, {**outcomes, "own": "failed"}) == ("excluded", "own failed")
    assert decide(status_gate("shared"), outcomes) == ("eligible", "")
    alone = replace(status_gate("shared"), source_call_id="shared")
    assert decide(alone, outcomes) == ("excluded", "no result for target")


def test_a_good_value_never_makes_up_for_a_failed_op() -> None:
    assert decide(metric_gate("a"), {"a": "failed"}, {"a": {"t1": 50.0}}) == (
        "excluded",
        "a failed",
    )


@pytest.mark.parametrize(
    "condition",
    [
        {"kind": "status", "metric": "t1"},
        {"kind": "status", "threshold": 1.0},
        {"kind": "metric", "metric": "t1"},
        {"kind": "metric", "threshold": 1.0},
        {"kind": "metric", "metric": "", "threshold": 1.0},
        # A comparison with NaN is never true, so it would exclude every target silently.
        {"kind": "metric", "metric": "t1", "threshold": math.nan},
    ],
)
def test_a_condition_that_cannot_be_checked_is_refused(condition: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"'f@0'.*condition"):
        ConditionGate(gate_id="f@0", filter_id="f", target="0", op_ids=("a",), **condition)
    with pytest.raises(ValueError, match=r"'f'.*condition"):
        PlannedFilter(filter_id="f", targets=("0",), source_step="s", **condition)


def test_gates_and_decisions_are_plain_values() -> None:
    gate = ConditionGate(
        "f@0",
        "f",
        "0",
        "metric",
        ("a", "b"),
        metric="t1",
        threshold=1.0,
        metric_op_id="b",
        metric_outputs=("t1", "rough_t1"),
        after_op_id="barrier:1",
    )

    assert gate.reads == ("a", "b", "barrier:1")
    assert json.loads(json.dumps(gate.to_json())) == gate.to_json()
    assert hash(gate) == hash(replace(gate)) and gate == replace(gate)
    assert GateDecision("f@0", "f", "0", "eligible") == evaluate_gate(
        status_gate("a"), {"a": "succeeded"}, {}
    )


def test_normalize_metric_value_reads_every_form_an_output_takes() -> None:
    assert normalize_metric_value({"value": "1.5"}) == 1.5
    assert normalize_metric_value(SimpleNamespace(value=0)) == 0.0
    assert normalize_metric_value(None) is None
    with pytest.raises(ValueError, match="must be numeric"):
        normalize_metric_value("fast")
