"""The Workflow Core V2 scheduling fields of calibration steps: ``auto``, rounds alone,
``batch``, ``target_planner``, ``target_planner_options``, ``targets_from`` and ``max_parallel_ops``.

A spec that sets none of them dumps, and so digests, exactly as before they existed."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from qdash.datamodel.calibration_spec import (
    BringUpStep,
    CalibrationSpec,
    OneQubitStep,
    TwoQubitStep,
)
from qdash.datamodel.task_call import plan_digest


def spec(*steps: dict[str, Any], targets: dict[str, Any] | None = None) -> CalibrationSpec:
    return CalibrationSpec.model_validate(
        {"spec_version": 4, "targets": targets or {"qids": ["0", "1"]}, "steps": list(steps)}
    )


def one_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "OneQubit", "tasks": [{"name": "CheckT1"}], **fields}


def two_qubit(**fields: Any) -> dict[str, Any]:
    return {"type": "TwoQubit", "tasks": [{"name": "CheckCrossResonance"}], **fields}


CALL = {
    "name": "CheckT1",
    "call_id": "CheckT1",
    "run": None,
    "input": None,
    "update_calibration_parameters": None,
    "on_failure": None,
}
CR_CALL = {**CALL, "name": "CheckCrossResonance", "call_id": "CheckCrossResonance"}
NEW_FIELDS = ("target_planner", "target_planner_options", "batch", "targets_from")


def test_a_spec_without_the_new_fields_dumps_and_digests_as_before() -> None:
    before = spec(one_qubit(), {"type": "BringUp"}, two_qubit())

    dumped = before.model_dump(mode="json")

    # The dump of spec version 3 as it was: no new field, and the historic defaults.
    assert dumped["steps"] == [
        {
            "type": "OneQubit",
            "step_id": None,
            "tasks": [CALL],
            "execution_mode": "auto",
            "continue_on_failure": False,
        },
        {"type": "BringUp", "step_id": None, "tasks": None},
        {
            "type": "TwoQubit",
            "step_id": None,
            "tasks": [CR_CALL],
            "max_parallel_ops": 10,
            "continue_on_failure": False,
        },
    ]
    assert before.plan_digest() == plan_digest(dumped)
    # Setting each new field to its default changes nothing.
    explicit = spec(
        one_qubit(
            target_planner=None, target_planner_options=None, batch=None, max_parallel_ops=None
        ),
        {"type": "BringUp", "target_planner": None, "batch": None, "max_parallel_ops": None},
        two_qubit(target_planner=None, target_planner_options=None, batch=None, targets_from=None),
    )
    assert explicit.plan_digest() == before.plan_digest()


@pytest.mark.parametrize(
    "step",
    [
        one_qubit(target_planner="qubex-local-slot"),
        one_qubit(target_planner_options={"strict_rounds": True}),
        one_qubit(batch=False),
        one_qubit(batch=True),
        one_qubit(max_parallel_ops=2),
    ],
)
def test_a_set_field_is_written_and_changes_the_digest(step: dict[str, Any]) -> None:
    base = spec(one_qubit())

    changed = spec(step)

    assert changed.plan_digest() != base.plan_digest()
    written = changed.model_dump(mode="json")["steps"][0]
    for name in ("target_planner", "target_planner_options", "batch", "max_parallel_ops"):
        assert (name in written) == (name in step)


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (OneQubitStep, {"tasks": [{"name": "CheckT1"}]}),
        (BringUpStep, {}),
        (TwoQubitStep, {"tasks": [{"name": "CheckCrossResonance"}]}),
    ],
)
def test_every_calibration_step_takes_the_auto_mode(model: Any, fields: dict[str, Any]) -> None:
    step = model.model_validate(
        {"type": model.__name__.removesuffix("Step"), **fields, "execution_mode": "auto"}
    )

    assert step.execution_mode == "auto"
    # BringUp leaves its default out, as it always has, so that its digest stays as it was.
    written = step.model_dump(mode="json").get("execution_mode")
    assert written == (None if model is BringUpStep else "auto")


@pytest.mark.parametrize("mode", [None, "auto"])
def test_rounds_alone_run_as_manual_rounds(mode: str | None) -> None:
    given = {} if mode is None else {"execution_mode": mode}

    qubits = OneQubitStep.model_validate(one_qubit(rounds=[["0"], ["1"]], **given))
    pairs = TwoQubitStep.model_validate(two_qubit(rounds=[[["0", "1"]]], **given))

    assert qubits.execution_mode == pairs.execution_mode == "manual"
    # Written as the manual rounds they are: the same digest as the explicit spelling.
    explicit = spec(one_qubit(rounds=[["0"], ["1"]], execution_mode="manual"))
    assert spec(one_qubit(rounds=[["0"], ["1"]], **given)).plan_digest() == explicit.plan_digest()


@pytest.mark.parametrize(
    ("step", "problem"),
    [
        (one_qubit(execution_mode="parallel_batch", rounds=[["0"]]), "rounds is only accepted"),
        (two_qubit(execution_mode="automatic", rounds=[[["0", "1"]]]), "rounds is only accepted"),
        (one_qubit(execution_mode="sequential"), "Input should be"),
        (one_qubit(execution_mode="parallel_by_round"), "Input should be"),
        ({"type": "BringUp", "execution_mode": "parallel_by_mux"}, "Input should be"),
        (one_qubit(rounds=[["0"]], batch=True), "batch=true would regroup the rounds"),
        (two_qubit(rounds=[[["0", "1"]]], batch=True), "batch=true would regroup the rounds"),
        (one_qubit(execution_mode="parallel_batch", batch=False), "batch=false contradicts"),
        (
            {"type": "BringUp", "execution_mode": "simultaneous_spectroscopy", "batch": False},
            "batch=false contradicts",
        ),
        (one_qubit(rounds=[["0"]], target_planner="qubex-local-slot"), "a target planner plans"),
        (two_qubit(rounds=[[["0", "1"]]], target_planner_options={}), "a target planner plans"),
        (one_qubit(rounds=[["0"]], max_parallel_ops=2), "max_parallel_ops would split"),
        (
            one_qubit(execution_mode="parallel_batch", max_parallel_workers=2, max_parallel_ops=2),
            "set one of them",
        ),
        (two_qubit(targets_from="cr", target_planner="qubex-cr"), "it takes no target planner"),
        (two_qubit(targets_from="cr", rounds=[[["0", "1"]]]), "manual rounds fix their own"),
        (one_qubit(target_planner="Qubex CR"), "should match pattern"),
        (one_qubit(max_parallel_ops=0), "greater than or equal to 1"),
        (one_qubit(max_parallel_ops=True), "valid integer"),
    ],
)
def test_contradicting_fields_are_refused(step: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValidationError, match=problem):
        spec(step)


def test_targets_from_names_an_earlier_two_qubit_step() -> None:
    cr = two_qubit(step_id="cr")
    zx = {"type": "TwoQubit", "step_id": "zx", "tasks": [{"name": "CheckZX90"}]}

    reused = spec(cr, {**zx, "targets_from": "cr"})

    assert isinstance(reused.steps[1], TwoQubitStep) and reused.steps[1].targets_from == "cr"
    with pytest.raises(ValidationError, match="'cr', which is not an earlier step"):
        spec({**zx, "targets_from": "cr"}, cr)
    with pytest.raises(ValidationError, match="a OneQubit step; it reuses the couplings"):
        spec(one_qubit(step_id="cr"), {**zx, "targets_from": "cr"})


def test_the_two_qubit_cap_keeps_its_meaning() -> None:
    # TwoQubit's max_parallel_ops is still the CR group cap: written for automatic steps.
    step = TwoQubitStep.model_validate(two_qubit(execution_mode="auto"))

    assert step.model_dump(mode="json")["max_parallel_ops"] == 10
    assert not any(name in step.model_dump(mode="json") for name in NEW_FIELDS)


def test_targets_from_may_not_name_a_step_in_manual_rounds() -> None:
    manual = two_qubit(step_id="cr", rounds=[[["0", "1"]]])
    zx = {"type": "TwoQubit", "step_id": "zx", "tasks": [{"name": "CheckZX90"}]}

    with pytest.raises(ValidationError, match="runs manual rounds and so plans no couplings"):
        spec(manual, {**zx, "targets_from": "cr"})


@pytest.mark.parametrize("value", ["false", "true", 1, 0])
def test_batch_takes_only_true_or_false(value: Any) -> None:
    with pytest.raises(ValidationError, match="valid boolean"):
        spec(one_qubit(batch=value))


@pytest.mark.parametrize(
    "step",
    [
        one_qubit(execution_mode=None, rounds=[["0"]]),
        two_qubit(execution_mode=None, rounds=[[["0", "1"]]]),
    ],
)
def test_rounds_with_a_null_mode_are_refused(step: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as refused:
        spec(step)

    # Refused as the null the caller sent, as both SDKs refuse it.
    [error] = [e for e in refused.value.errors() if e["loc"][-1] == "execution_mode"]
    assert error["input"] is None


# A set would become a list in hash order: a round's order, or a pair's direction, would
# then follow PYTHONHASHSEED.
UNORDERED_QUBIT_ROUNDS = [
    {("0",), ("1",)},
    [{"0", "1"}],
    [["0"], frozenset({"1", "2"})],
]
UNORDERED_PAIR_ROUNDS = [
    {(("0", "1"),)},
    [{("0", "1")}],
    [[{"0", "1"}]],
    [[frozenset({"0", "1"})]],
]


@pytest.mark.parametrize("rounds", UNORDERED_QUBIT_ROUNDS)
def test_qubit_rounds_must_be_ordered(rounds: Any) -> None:
    with pytest.raises(ValidationError, match="must be an ordered list"):
        OneQubitStep.model_validate(one_qubit(rounds=rounds))
    # As the second step of a spec, and with the mode written out.
    with pytest.raises(ValidationError, match="must be an ordered list"):
        spec(one_qubit(step_id="first"), one_qubit(execution_mode="manual", rounds=rounds))


@pytest.mark.parametrize("rounds", UNORDERED_PAIR_ROUNDS)
def test_pair_rounds_must_be_ordered(rounds: Any) -> None:
    with pytest.raises(ValidationError, match="must be an ordered list"):
        TwoQubitStep.model_validate(two_qubit(rounds=rounds))
    # With explicit coupling targets, as the second step of a spec.
    with pytest.raises(ValidationError, match="must be an ordered list"):
        spec(
            two_qubit(step_id="first"),
            two_qubit(step_id="second", rounds=rounds),
            targets={"pairs": [["0", "1"], ["2", "3"]]},
        )


@pytest.mark.parametrize("pairs", [[{"0", "1"}], [frozenset({"0", "1"})], {("0", "1")}])
def test_target_pairs_must_be_ordered(pairs: Any) -> None:
    with pytest.raises(ValidationError, match="must be an ordered list"):
        spec(two_qubit(), targets={"pairs": pairs})


def test_ordered_rounds_and_pairs_still_pass_as_lists_or_tuples() -> None:
    qubits = OneQubitStep.model_validate(one_qubit(rounds=(("0", "8"), ["1"])))
    pairs = TwoQubitStep.model_validate(two_qubit(rounds=[(("0", "1"), ["4", "5"])]))

    assert qubits.rounds == [["0", "8"], ["1"]]
    assert pairs.rounds == [[["0", "1"], ["4", "5"]]]
    assert spec(two_qubit(), targets={"pairs": [("0", "1")]}).targets.pairs == [["0", "1"]]


def test_ordered_iterators_pass_once_in_their_order() -> None:
    # zip, a generator and iter() keep their order, and with it each pair's direction.
    targets = spec(two_qubit(), targets={"pairs": zip(["1", "2"], ["0", "3"], strict=True)})
    pairs = TwoQubitStep.model_validate(two_qubit(rounds=[[iter(["1", "0"])]]))
    qubits = OneQubitStep.model_validate(one_qubit(rounds=(r for r in [["0", "8"], ["1"]])))

    assert targets.targets.pairs == [["1", "0"], ["2", "3"]]
    assert pairs.rounds == [[["1", "0"]]]
    assert qubits.rounds == [["0", "8"], ["1"]]


@pytest.mark.parametrize("pairs", [{"a": 1}.keys(), [{"0": 1, "1": 2}.keys()]])
def test_dict_views_are_unordered_too(pairs: Any) -> None:
    with pytest.raises(ValidationError, match="must be an ordered list"):
        spec(two_qubit(), targets={"pairs": pairs})


def test_unordered_pairs_inside_other_iterables_are_found() -> None:
    # dict.values() is neither a sequence nor an iterator: it is read, so its sets are seen.
    with pytest.raises(ValidationError, match="must be an ordered list"):
        TwoQubitStep.model_validate(two_qubit(rounds=[{"AB": {"0", "1"}}.values()]))
    with pytest.raises(ValidationError, match="must be an ordered list"):
        spec(two_qubit(), targets={"pairs": {"AB": {"0", "1"}}.values()})
    ordered = TwoQubitStep.model_validate(two_qubit(rounds=[{"AB": ("1", "0")}.values()]))
    assert ordered.rounds == [[["1", "0"]]]
    reused = spec(two_qubit(), targets={"pairs": {"AB": ("1", "0")}.values()})
    assert reused.targets.pairs == [["1", "0"]]
