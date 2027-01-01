"""Calibration definition cases shared with the TypeScript SDK.

``sdks/testdata/calibration_definitions.json`` holds the cases; the TypeScript SDK runs the same
file against ``@oqtopus-team/qdash-sdk/calibration`` and ``tests/qdash/calibration`` checks the
expected JSON against the server's models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from qdash.calibration import (
    SPEC_VERSION,
    STEP_TYPES,
    Barrier,
    BringUp,
    CouplingTargets,
    FilterByMetric,
    FilterByStatus,
    MuxTargets,
    OneQubit,
    QubitTargets,
    TaskCall,
    calibration_spec,
    sweep,
)

CASES: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[2] / "testdata" / "calibration_definitions.json").read_text(
        encoding="utf-8"
    )
)
TARGETS: dict[str, Any] = {
    "QubitTargets": QubitTargets,
    "MuxTargets": MuxTargets,
    "CouplingTargets": CouplingTargets,
}


def materialize(value: Any) -> Any:
    """Fixture values with ``$sweep`` and ``$task`` markers built by the Python definitions."""
    if isinstance(value, list):
        return [materialize(entry) for entry in value]
    if isinstance(value, dict):
        if set(value) == {"$sweep"}:
            constructor, *arguments = value["$sweep"]
            return getattr(sweep, constructor)(*arguments)
        if set(value) == {"$task"}:
            return TaskCall(**materialize(value["$task"]))
        return {key: materialize(entry) for key, entry in value.items()}
    return value


def build(case: dict[str, Any]) -> Any:
    """The JSON the Python definitions write for one case."""
    kind = case["kind"]
    if kind == "task_call":
        return TaskCall(**materialize(case["fields"])).to_spec()
    if kind == "targets":
        return TARGETS[case["type"]](**materialize(case["fields"])).to_spec()
    if kind == "step":
        return STEP_TYPES[case["type"]](**materialize(case["fields"])).to_spec()
    assert kind == "spec", kind
    targets = TARGETS[case["targets"]["type"]](**materialize(case["targets"]["fields"]))
    steps = [STEP_TYPES[step["type"]](**materialize(step["fields"])) for step in case["steps"]]
    return calibration_spec(targets, steps, **materialize(case["options"]))


def ids(case: dict[str, Any]) -> str:
    return cast("str", case["name"])


@pytest.mark.parametrize("case", CASES["valid"] + CASES["server_only"], ids=ids)
def test_valid_cases_serialize_as_expected(case: dict[str, Any]) -> None:
    built = build(case)
    # Through JSON, as the SDK sends it.
    assert json.loads(json.dumps(built)) == case["expected"]


@pytest.mark.parametrize("case", CASES["invalid"], ids=ids)
def test_invalid_cases_are_refused_locally(case: dict[str, Any]) -> None:
    with pytest.raises((ValueError, TypeError)):
        build(case)


def test_the_fixture_lists_every_definition_field() -> None:
    assert CASES["task_call_fields"] == list(TaskCall.model_fields)
    assert {name: list(cls.model_fields) for name, cls in STEP_TYPES.items()} == CASES[
        "step_fields"
    ]


def test_bring_up_omits_an_unset_worker_cap() -> None:
    assert BringUp(execution_mode="parallel_batch").to_spec() == {
        "type": "BringUp",
        "execution_mode": "parallel_batch",
    }
    assert BringUp(execution_mode="parallel_batch", max_parallel_workers=4).to_spec() == {
        "type": "BringUp",
        "execution_mode": "parallel_batch",
        "max_parallel_workers": 4,
    }


def test_bring_up_refuses_a_worker_cap_outside_parallel_batch() -> None:
    with pytest.raises(ValueError, match="max_parallel_workers applies only"):
        BringUp(max_parallel_workers=4)


def test_one_qubit_sends_a_worker_cap_only_for_parallel_batch() -> None:
    tasks = [TaskCall(name="CheckRabi")]
    assert (
        "max_parallel_workers"
        not in OneQubit(tasks=tasks, execution_mode="parallel_batch").to_spec()
    )
    assert (
        OneQubit(tasks=tasks, execution_mode="parallel_batch", max_parallel_workers=4).to_spec()[
            "max_parallel_workers"
        ]
        == 4
    )
    with pytest.raises(ValueError, match="max_parallel_workers applies only"):
        OneQubit(tasks=tasks, max_parallel_workers=4)


def test_every_step_type_has_a_valid_and_an_invalid_case() -> None:
    def covered(section: str) -> set[str]:
        types: set[str] = set()
        for case in CASES[section]:
            if case["kind"] == "step":
                types.add(case["type"])
            elif case["kind"] == "spec":
                types.update(step["type"] for step in case["steps"])
        return types

    assert covered("valid") == set(STEP_TYPES)
    assert {case["type"] for case in CASES["invalid"] if case["kind"] == "step"} == set(STEP_TYPES)


def test_a_barrier_takes_only_a_step_id() -> None:
    assert Barrier().to_spec() == {"type": "Barrier"}
    assert Barrier(step_id="sync").to_spec() == {"type": "Barrier", "step_id": "sync"}
    with pytest.raises(ValidationError, match="step_id"):
        Barrier(step_id="Not An Id")
    # A barrier has one meaning: there is no scope, mode or wait option to set.
    for option in ("scope", "wait_for_all", "streaming", "tasks"):
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            Barrier(**{option: "all"})


def test_filters_have_no_scope_switch() -> None:
    assert set(FilterByStatus.model_fields) == {"step", "call_id"}
    assert set(FilterByMetric.model_fields) == {"step", "call_id", "metric", "threshold"}


def test_the_sdk_writes_spec_version_4_with_barriers_where_they_were_put() -> None:
    steps = [
        OneQubit(tasks=[TaskCall(name="CheckRabi")]),
        Barrier(),
        FilterByStatus(),
        Barrier(step_id="sync"),
    ]

    spec = calibration_spec(QubitTargets(["0"]), steps)

    assert SPEC_VERSION == spec["spec_version"] == 4
    assert [step["type"] for step in spec["steps"]] == [
        "OneQubit",
        "Barrier",
        "FilterByStatus",
        "Barrier",
    ]
