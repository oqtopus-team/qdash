"""A scheduling policy is written and tested offline, with plain ``SchedulingOp`` instances."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import pytest

from qdash.plugin_sdk import SchedulingContext, SchedulingOp, SchedulingPolicy
from qdash.plugin_sdk.testing import IdleSchedulingContext

if TYPE_CHECKING:
    from collections.abc import Iterable


class WidestFirst:
    name = "widest-first"

    def select(
        self, ready: tuple[SchedulingOp, ...], context: SchedulingContext
    ) -> Iterable[SchedulingOp]:
        return sorted(ready, key=lambda op: -len(op.sites))


def test_a_policy_is_tested_without_qdash_core() -> None:
    policy: SchedulingPolicy = WidestFirst()
    narrow, wide = SchedulingOp("a", sites=("0",)), SchedulingOp("b", sites=("0", "1"))

    assert list(policy.select((narrow, wide), IdleSchedulingContext())) == [wide, narrow]


def test_an_op_cannot_be_changed_by_a_policy() -> None:
    op = SchedulingOp("a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        op.priority = 1  # ty: ignore[invalid-assignment]


def test_the_idle_context_admits_what_is_not_blocked_up_to_one_call() -> None:
    context = IdleSchedulingContext(max_batch_size=2, blocked=frozenset({"c"}))

    assert [context.may_start(op_id) for op_id in ("a", "c")] == [True, False]
    assert context.can_admit(["a", "b"])
    assert not context.can_admit([])
    assert not context.can_admit(["a", "c"])
    assert not context.can_admit(["a", "b", "d"])
