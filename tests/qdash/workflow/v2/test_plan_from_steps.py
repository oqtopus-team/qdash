"""Several steps in one V2 plan, ordered by their data rather than by step barriers."""

from __future__ import annotations

import pytest

from qdash.workflow.v2 import StepPlanInput, TaskCall, TaskRun, plan_from_calls, plan_from_steps

from .test_runner import REGISTRY, FakeBackend

QUBITS = ("0", "1", "2", "3")


def step(
    step_id: str, *names: str, targets: tuple[str, ...] = QUBITS, **flags: bool
) -> StepPlanInput:
    two_qubit = any("-" in target for target in targets)
    calls = tuple(TaskCall(name) for name in names)
    return StepPlanInput(step_id, targets, calls, is_two_qubit=two_qubit, **flags)


def barriers(plan_ops: tuple[TaskRun, ...]) -> list[str]:
    return [op.op_id for op in plan_ops if op.is_barrier]


def test_consecutive_steps_wait_only_for_what_they_read() -> None:
    plan = plan_from_steps(
        [
            step("freq", "CheckFreq"),
            step("amp", "CheckAmplitude"),
            step("cr", "CheckCR", targets=("0-1", "2-3")),
        ],
        REGISTRY,
        backend=FakeBackend(),
    )

    assert barriers(plan.ops) == []
    deps = plan.dependencies
    assert deps["amp:CheckAmplitude@0"] == {"freq:CheckFreq@0"}
    # A coupling reads its control's and its target's frequency, nothing of other qubits.
    assert deps["cr:CheckCR@0-1"] == {"freq:CheckFreq@0", "freq:CheckFreq@1"}
    assert deps["cr:CheckCR@2-3"] == {"freq:CheckFreq@2", "freq:CheckFreq@3"}
    assert next(op for op in plan.ops if op.op_id == "cr:CheckCR@0-1").mode == "cr"


def test_a_barrier_is_added_only_where_a_step_asks_and_never_twice() -> None:
    plan = plan_from_steps(
        [
            step("a", "CheckFreq", barrier_before=True),
            step("b", "CheckAmplitude", barrier_after=True),
            step("c", "CheckFreq", barrier_before=True, barrier_after=True),
        ],
        REGISTRY,
    )

    # Before "a" and after "c" there is nothing to separate; b|c share one barrier.
    assert barriers(plan.ops) == ["barrier:1"]
    assert [op.step_id for op in plan.ops].index("barrier:1") == 8
    assert "barrier:1" in plan.dependencies["c:CheckFreq@0"]
    assert plan.dependencies["barrier:1"] >= {"a:CheckFreq@0", "b:CheckAmplitude@3"}


def test_one_step_plans_the_same_as_plan_from_calls() -> None:
    calls = [TaskCall("CheckFreq"), TaskCall("CheckAmplitude")]

    single = plan_from_calls(QUBITS, calls, REGISTRY, step_id="s", backend=FakeBackend())
    stepped = plan_from_steps(
        [StepPlanInput("s", QUBITS, tuple(calls))], REGISTRY, name="s", backend=FakeBackend()
    )

    assert stepped == single


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([step("a", "CheckFreq"), step("a", "CheckAmplitude")], "repeat a step_id: \\['a'\\]"),
        ([step("a", "CheckFreq", targets=("0", "0"))], "step 'a': targets repeat"),
        ([StepPlanInput("a", ("0-1",), (TaskCall("CheckFreq"),))], "'0-1' is not a qubit"),
        ([step("a", "CheckCR")], "CheckCR is a coupling task, targets are qubits"),
        ([step("a", "Missing")], "task 'Missing' is not registered"),
    ],
)
def test_a_step_that_cannot_be_planned_is_refused(steps: list[StepPlanInput], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        plan_from_steps(steps, REGISTRY)


def empty(step_id: str, **flags: bool) -> StepPlanInput:
    return StepPlanInput(step_id, (), (TaskCall("CheckFreq"),), **flags)


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        # An empty first step asking for a barrier after it places none before "a".
        ([empty("e", barrier_after=True), step("a", "CheckFreq")], []),
        # An empty step between two steps separates nothing.
        (
            [
                step("a", "CheckFreq"),
                empty("e", barrier_before=True, barrier_after=True),
                step("b", "CheckAmplitude"),
            ],
            [],
        ),
        # An empty last step leaves no trailing barrier.
        ([step("a", "CheckFreq"), empty("e", barrier_before=True)], []),
        # A barrier one real step asked for survives an empty step in between.
        (
            [step("a", "CheckFreq", barrier_after=True), empty("e"), step("b", "CheckFreq")],
            ["barrier:1"],
        ),
        # A step without calls runs nothing either.
        (
            [
                step("a", "CheckFreq"),
                StepPlanInput("e", QUBITS, (), barrier_before=True, barrier_after=True),
                step("b", "CheckAmplitude"),
            ],
            [],
        ),
    ],
    ids=["empty-first", "empty-middle", "empty-last", "pending-kept", "no-calls"],
)
def test_a_step_without_ops_places_no_barrier(
    steps: list[StepPlanInput], expected: list[str]
) -> None:
    plan = plan_from_steps(steps, REGISTRY)

    assert barriers(plan.ops) == expected
    assert plan.ops[0].op_id != "barrier:1" and plan.ops[-1].op_id != "barrier:1"


def test_positional_calls_and_ops_bind_as_before_run_defaults_existed() -> None:
    call = TaskCall("CheckAmplitude", None, None, None, False)
    assert (call.update_params, call.run_defaults) == (False, None)
    [op] = plan_from_calls(["0"], [call], REGISTRY).ops
    assert op.update_params is False and op.writes == frozenset()

    after = frozenset({"s:CheckFreq@0"})
    positional = TaskRun(
        "s:CheckAmplitude@0", "s", "CheckAmplitude", "CheckAmplitude", ("0",),
        frozenset(), frozenset(), ("drive", "readout"), "prepare", frozenset(), "stop",
        None, None, "default", {"shots": 10}, {}, after,
    )  # fmt: skip
    assert positional.after == after
    assert dict(positional.run_defaults) == {}
    assert positional.task_params() == {"run": {"shots": 10}, "input": {}}


def test_a_plain_run_default_means_its_value() -> None:
    plain = TaskCall("CheckFreq", run_defaults={"detuning": 1.0})
    declared = TaskCall("CheckFreq", run_defaults={"detuning": {"value": 1.0}})

    [a] = plan_from_calls(["0"], [plain], REGISTRY).ops
    [b] = plan_from_calls(["0"], [declared], REGISTRY).ops

    assert (
        a.task_params()
        == b.task_params()
        == {
            "run": {},
            "run_parameters": {"detuning": {"value": 1.0}},
            "input": {},
        }
    )
    assert a.run_key == b.run_key
