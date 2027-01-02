"""What a plugin's scheduling policy is given, and what its proposals cannot do."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from itertools import combinations
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.workflow.core import (
    Batch,
    BatchPolicy,
    HardwareProfile,
    PlanBuilder,
    Scheduler,
    TaskCall,
    TaskSpec,
)
from qdash.workflow.core.policy import PluginPolicy

from .helpers import complete, line_device, op

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from qdash.plugin_sdk import SchedulingContext, SchedulingOp
    from qdash.workflow.core import TaskRun

PLAIN = (int, float, str, bool, type(None))


class Choosing:
    """A policy that proposes what ``choose`` returns, and keeps what it was given."""

    name = "choosing"

    def __init__(self, choose: Callable[[tuple[SchedulingOp, ...], Any], Iterable[Any]]) -> None:
        self.choose = choose
        self.seen: list[tuple[tuple[SchedulingOp, ...], SchedulingContext]] = []

    def select(self, ready: tuple[SchedulingOp, ...], context: SchedulingContext) -> Iterable[Any]:
        self.seen.append((ready, context))
        return self.choose(ready, context)


def scheduler(
    ops: Iterable[TaskRun], *, n: int = 4, mux_size: int = 1, **options: Any
) -> Scheduler:
    profile = options.pop("profile", None) or HardwareProfile("p", max_batch_size=4)
    engine = Scheduler(line_device(n, mux_size=mux_size), profile, **options)
    engine.submit(list(ops))
    return engine


def reachable(value: Any) -> Iterator[Any]:
    """``value`` and every value it holds."""
    yield value
    if dataclasses.is_dataclass(value):
        held: Iterable[Any] = [getattr(value, f.name) for f in dataclasses.fields(value)]
    elif isinstance(value, Mapping):
        held = [*value.keys(), *value.values()]
    elif isinstance(value, tuple | frozenset):
        held = value
    else:
        assert isinstance(value, PLAIN), f"a policy can reach {value!r}"
        return
    for item in held:
        yield from reachable(item)


def test_a_policy_reaches_plain_frozen_values_and_nothing_of_the_scheduler() -> None:
    policy = Choosing(lambda ready, context: ready)
    profile = HardwareProfile("p", max_batch_size=4, memory_budget_mib=100.0)
    engine = scheduler(
        [op(name, [str(i)], fusable=True) for i, name in enumerate("abcd")],
        profile=profile,
        max_in_flight_ops=3,
    )
    engine.dispatch(PluginPolicy(policy), 0.0)

    ((ready, context),) = policy.seen
    kinds = {type(value) for value in reachable((ready, context))}
    assert all(
        kind in (*PLAIN, tuple, frozenset, MappingProxyType)
        or (dataclasses.is_dataclass(kind) and cast("Any", kind).__dataclass_params__.frozen)
        for kind in kinds
    ), kinds
    assert not hasattr(context, "__dict__")
    assert not any(hasattr(context, name) for name in ("scheduler", "_view", "store", "profile"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        cast("Any", context).may_start_ids = frozenset()


def test_the_context_is_the_state_the_decision_began_with() -> None:
    answers: list[tuple[int, bool]] = []

    def one_by_one(ready: tuple[SchedulingOp, ...], context: SchedulingContext) -> Iterator[str]:
        for name in ("a", "b"):
            answers.append((context.in_flight, context.may_start("b")))
            yield name

    engine = scheduler([op("a", ["0"]), op("b", ["1"]), op("c", ["0"])], max_in_flight_ops=1)
    started = engine.dispatch(PluginPolicy(Choosing(one_by_one)), 0.0)

    # What the first proposal took does not show, and admission still refuses the second.
    assert [batch.op_ids for batch in started] == [("a",)]
    assert answers == [(0, True), (0, True)]
    policy = Choosing(lambda ready, context: [])
    engine.dispatch(PluginPolicy(policy), 0.0)
    ((_, context),) = policy.seen
    assert (context.in_flight, context.may_start("b"), context.can_admit(["b"])) == (
        1, False, False,
    )  # fmt: skip


CASES: dict[str, dict[str, Any]] = {
    "one call": {},
    "a memory budget": {
        "profile": HardwareProfile(
            "p", max_batch_size=4, memory_budget_mib=250.0, memory_mib_per_target=100.0
        )
    },
    "an in-flight cap": {"max_in_flight_ops": 2},
    "a step cap": {"step_caps": {"s": 1}},
    "a shared line": {"mux_size": 2, "fields": {"disjoint_resources": True}},
    "its own bound": {"fields": {"max_batch_size": 2}},
    "a pair at most": {"profile": HardwareProfile("p", max_batch_size=2)},
}


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("case", CASES)
def test_the_context_answers_as_the_scheduler_would(case: str, *, running: bool) -> None:
    options = dict(CASES[case])
    fields = options.pop("fields", {})
    ops = [
        *(op(f"s{i}", [str(i)], fusable=True, **fields) for i in range(4)),
        *(op(f"again{i}", [str(i)], fusable=True, **fields) for i in range(2)),
        op("other-task", ["3"], task="U", fusable=True),
        op("other-step", ["2"], step="t", fusable=True),
        op("alone", ["1"]),
        op("later", ["0"], after=frozenset({"s0"})),
    ]
    engine = scheduler(ops, **options)
    if running:
        engine.admit(Batch("running", (ops[3],)), 0.0)
    policy = Choosing(lambda ready, context: [] if running else [ready[0]])
    wanted = {
        ids: bool(engine.can_admit(Batch("probe", tuple(ids_ops)), 0.0))
        for size in (1, 2, 3)
        for ids_ops in combinations(ops, size)
        for ids in [tuple(o.op_id for o in ids_ops)]
    }
    engine.dispatch(PluginPolicy(policy), 0.0)

    ((_, context),) = policy.seen
    assert {ids: context.can_admit(ids) for ids in wanted} == wanted
    assert {ids[0]: context.may_start(ids[0]) for ids in wanted if len(ids) == 1} == {
        ids[0]: ok for ids, ok in wanted.items() if len(ids) == 1
    }
    assert not context.can_admit([])
    assert not context.can_admit(["s1", "s1"])
    assert not context.can_admit(["s1", "unknown"])


def test_no_policy_measures_two_steps_in_one_call() -> None:
    specs = {"T": TaskSpec("T", fusable=True, max_batch_size=4)}
    builder = PlanBuilder("steps")
    for step, sites in (("first", ("0", "1")), ("second", ("2", "3"))):
        builder.add_sites(step, sites, [TaskCall("T")])
    engine = scheduler(builder.build(specs).ops)
    policy = Choosing(lambda ready, context: [ready])

    started = engine.dispatch(PluginPolicy(policy), 0.0)

    assert [batch.op_ids for batch in started] == [
        ("first:T@0", "first:T@1"), ("second:T@2", "second:T@3"),
    ]  # fmt: skip
    ((ready, context),) = policy.seen
    assert len({(o.task, o.call_id, o.mode) for o in ready}) == 1
    keys = {step: {o.group_key for o in ready if o.step_id == step} for step in ("first", "second")}
    assert len(keys["first"]) == len(keys["second"]) == 1
    assert keys["first"] != keys["second"]
    assert not context.can_admit([ready[0].op_id, ready[2].op_id])


def test_a_batch_hint_stays_a_preference_a_policy_may_set_aside() -> None:
    ops = [op(name, [str(i)], fusable=True, batch_hint=name) for i, name in enumerate("ab")]
    policy = PluginPolicy(Choosing(lambda ready, context: [ready]))

    assert [b.op_ids for b in scheduler(ops).dispatch(BatchPolicy(), 0.0)] == [("a",), ("b",)]
    assert [b.op_ids for b in scheduler(ops).dispatch(policy, 0.0)] == [("a", "b")]


def test_a_policy_is_not_asked_when_nothing_is_ready() -> None:
    policy = Choosing(lambda ready, context: [ready[0]])
    engine = scheduler([op("a", ["0"])])
    (batch,) = engine.dispatch(PluginPolicy(policy), 0.0)

    assert engine.dispatch(PluginPolicy(policy), 0.0) == []
    complete(engine, batch, 1.0)
    assert engine.dispatch(PluginPolicy(policy), 1.0) == []
    assert len(policy.seen) == 1
