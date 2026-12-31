"""Several steps in one V2 plan, ordered by their data rather than by step barriers."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.workflow.core import BatchPolicy, HardwareProfile, Scheduler, TaskCall, TaskRun
from qdash.workflow.core.scheduler import OpOutcome
from qdash.workflow.planning import StepPlanInput, plan_from_calls, plan_from_steps

from ..core.fakes import REGISTRY, FakeBackend
from ..core.helpers import line_device

QUBITS = ("0", "1", "2", "3")


def step(
    step_id: str, *names: str, targets: tuple[str, ...] = QUBITS, **flags: Any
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
        ([step("a", "CheckFreq", rounds=(("0", "1"),))], "rounds .* must name its targets"),
        ([step("a", "CheckFreq", rounds=((), QUBITS))], "step 'a' has an empty round"),
    ],
)
def test_a_step_that_cannot_be_planned_is_refused(steps: list[StepPlanInput], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        plan_from_steps(steps, REGISTRY)


def empty(
    step_id: str, *, barrier_before: bool = False, barrier_after: bool = False
) -> StepPlanInput:
    return StepPlanInput(
        step_id,
        (),
        (TaskCall("CheckFreq"),),
        barrier_before=barrier_before,
        barrier_after=barrier_after,
    )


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


def test_rounds_run_in_order_isolated_by_ordering_barriers() -> None:
    plan = plan_from_steps(
        [
            step("x", "CheckFreq"),
            step("a", "CheckAmplitude", rounds=(("0", "2"), ("1", "3"))),
            step("y", "CheckFreq"),
        ],
        REGISTRY,
    )

    sequence = [op.op_id for op in plan.ops if op.step_id != "x" and op.step_id != "y"]
    assert sequence == [
        "barrier:1",
        "a:CheckAmplitude@0",
        "a:CheckAmplitude@2",
        "barrier:2",
        "a:CheckAmplitude@1",
        "a:CheckAmplitude@3",
        "barrier:3",
    ]
    assert {op.on_failure for op in plan.ops if op.is_barrier} == {"continue"}
    assert plan.dependencies["a:CheckAmplitude@1"] >= {"barrier:2"}
    assert plan.dependencies["y:CheckFreq@0"] >= {"barrier:3"}


def test_a_stopping_barrier_wins_over_an_ordering_one() -> None:
    plan = plan_from_steps(
        [
            step("a", "CheckFreq", rounds=(QUBITS,), barrier_after=True),
            step("b", "CheckAmplitude"),
        ],
        REGISTRY,
    )

    assert [(op.op_id, op.on_failure) for op in plan.ops if op.is_barrier] == [
        ("barrier:1", "stop")
    ]


def drive(
    steps: list[StepPlanInput], failing: str, *, ambiguous: bool = False
) -> tuple[dict[str, str], list[list[str]]]:
    """Run ``steps`` with ``failing`` failing (or leaving the device in an unknown state):
    each op's status, and what started together."""
    plan = plan_from_steps(steps, REGISTRY)
    engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit(plan.ops)
    waves: list[list[str]] = []
    now = 0.0
    while batches := engine.dispatch(BatchPolicy(), now):
        waves.append(sorted(op.op_id for batch in batches for op in batch.ops))
        for batch in batches:
            now += 1.0
            if ambiguous and failing in batch.op_ids:
                engine.complete_batch(batch.batch_id, {}, now, ambiguous=True)
                continue
            outcomes = {
                op.op_id: OpOutcome("failed", error="no fit")
                if op.op_id == failing
                else OpOutcome("succeeded")
                for op in batch.ops
            }
            engine.complete_batch(batch.batch_id, outcomes, now)
    return {op.op_id: engine.status(op.op_id) for op in plan.ops if not op.is_barrier}, waves


def test_a_failure_in_a_round_skips_only_what_depends_on_it() -> None:
    status, waves = drive(
        [step("a", "CheckFreq", rounds=(("0", "2"), ("1", "3"))), step("b", "CheckAmplitude")],
        failing="a:CheckFreq@0",
    )

    assert waves[:2] == [
        ["a:CheckFreq@0", "a:CheckFreq@2"],
        ["a:CheckFreq@1", "a:CheckFreq@3"],
    ]
    assert status == {
        "a:CheckFreq@0": "failed",
        "a:CheckFreq@2": "succeeded",
        "a:CheckFreq@1": "succeeded",
        "a:CheckFreq@3": "succeeded",
        "b:CheckAmplitude@0": "skipped",
        "b:CheckAmplitude@1": "succeeded",
        "b:CheckAmplitude@2": "succeeded",
        "b:CheckAmplitude@3": "succeeded",
    }


def test_a_failure_before_a_stopping_barrier_skips_everything_after_it() -> None:
    status, _ = drive(
        [step("a", "CheckFreq", barrier_after=True), step("b", "CheckAmplitude")],
        failing="a:CheckFreq@0",
    )

    assert [status[f"b:CheckAmplitude@{q}"] for q in QUBITS] == ["skipped"] * 4


def test_an_op_skipped_before_an_ordering_barrier_still_releases_it() -> None:
    # c@0 is skipped (its input failed) before the ordering barrier of "d"; "d" still runs.
    status, _ = drive(
        [
            step("a", "CheckFreq"),
            step("c", "CheckAmplitude"),
            step("d", "CheckFreq", targets=("1",), rounds=(("1",),)),
        ],
        failing="a:CheckFreq@0",
    )

    assert status["c:CheckAmplitude@0"] == "skipped"
    assert status["d:CheckFreq@1"] == "succeeded"


STOP_THEN_ROUNDS = [
    step("a", "CheckFreq", targets=("0",), barrier_after=True),
    step("r", "CheckFreq", targets=("1", "2"), rounds=(("1",), ("2",))),
    step("t", "CheckFreq", targets=("3",)),
]


@pytest.mark.parametrize("ambiguous", [False, True], ids=["failed", "ambiguous"])
def test_a_skipped_stopping_barrier_skips_the_ordering_barriers_after_it(ambiguous: bool) -> None:
    status, waves = drive(STOP_THEN_ROUNDS, failing="a:CheckFreq@0", ambiguous=ambiguous)

    assert waves == [["a:CheckFreq@0"]]
    assert status == {
        "a:CheckFreq@0": "ambiguous" if ambiguous else "failed",
        "r:CheckFreq@1": "skipped",
        "r:CheckFreq@2": "skipped",
        "t:CheckFreq@3": "skipped",
    }


def test_an_ordering_barrier_waits_for_the_stopping_barrier_before_it() -> None:
    steps = [step("a", "CheckFreq", targets=("0", "3"), barrier_after=True), *STOP_THEN_ROUNDS[1:]]
    plan = plan_from_steps(steps, REGISTRY)
    engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p"))
    engine.submit(plan.ops)
    batches = {op.op_id: b for b in engine.dispatch(BatchPolicy(), 0.0) for op in b.ops}
    assert set(batches) == {"a:CheckFreq@0", "a:CheckFreq@3"}

    engine.complete_batch(
        batches["a:CheckFreq@0"].batch_id,
        {"a:CheckFreq@0": OpOutcome("failed", error="no fit")},
        1.0,
    )

    # a@3 still runs, yet nothing after the stopping barrier is left to start.
    assert engine.status("a:CheckFreq@3") == "running"
    later = [op.op_id for op in plan.ops if not op.op_id.startswith("a:")]
    assert {engine.status(op_id) for op_id in later} == {"skipped"}
    assert engine.dispatch(BatchPolicy(), 1.0) == []


def test_a_stopping_barrier_after_rounds_sees_a_failure_in_an_earlier_round() -> None:
    steps = [
        step("a", "CheckFreq", targets=("0", "1"), rounds=(("0",), ("1",)), barrier_after=True),
        step("b", "CheckFreq", targets=("2",)),
    ]
    plan = plan_from_steps(steps, REGISTRY)
    stop = next(op for op in plan.ops if op.is_barrier and op.on_failure == "stop")
    assert "a:CheckFreq@0" in plan.dependencies[stop.op_id]

    status, _ = drive(steps, failing="a:CheckFreq@0")

    assert status == {
        "a:CheckFreq@0": "failed",
        "a:CheckFreq@1": "succeeded",
        "b:CheckFreq@2": "skipped",
    }
