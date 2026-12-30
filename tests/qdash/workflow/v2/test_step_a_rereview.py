"""Step A re-review regressions: a commit prepared against a store that changed is never
published, planned per-output destinations are enforced exactly, task IDs never reuse a
stored one, and undeclared outputs are refused even without a value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.v2 import Engine, ParamStore, TaskCall, plan_from_calls, task_id_of
from qdash.workflow.v2.engine import UNSUCCESSFUL

from .fakes import CW, FREQ, Publishing
from .test_step_a_review import X, to_commit
from .v2_helpers import line_device, op, profile

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.workflow.v2.model import ParamKey


DEP = ("0", "dep")


def test_b2_every_change_moves_the_store_revision():
    store = ParamStore()
    assert store.revision == 0
    store.commit(DEP, 1.0, at=0.0, source_op_id="a")
    store.commit(X, 2.0, at=0.0, source_op_id="b", dependency_versions={DEP: 1})
    assert store.revision == 2
    assert store.invalidate(DEP, "drift") == (DEP, X)
    assert store.revision == 4
    assert store.invalidate(DEP, "again") == ()
    assert store.revision == 4


def test_b2_an_invalidation_after_prepare_voids_the_commit():
    store = ParamStore()
    store.commit(DEP, 1.0, at=0.0, source_op_id="seed")
    prepared = store.prepare_commit_many(
        {X: 2.0}, at=1.0, source_op_id="w", dependency_versions={DEP: 1}
    )
    store.invalidate(DEP, "bad")
    revision = store.revision
    with pytest.raises(ValueError, match="older store"):
        store.apply_commit(prepared)
    assert store.value(X) is None and store.revision == revision
    assert store.next_commit_id == 2


def meddling_engine(
    meddle: Callable[[ParamStore], object],
) -> tuple[Engine, list[Mapping[ParamKey, Any]]]:
    store = ParamStore()
    store.commit(DEP, 1.0, at=-1.0, source_op_id="seed")
    engine = Engine(line_device(2, mux_size=1), profile(), store=store)
    writer = op("w", ["0"], reads=[DEP], writes=[X], on_failure="continue")
    engine.submit([writer, op("r", ["0"], reads=[X])])
    to_commit(engine, writer, {X: 2.0})
    persisted: list[Mapping[ParamKey, Any]] = []

    def persist(values: Mapping[ParamKey, Any]) -> None:
        persisted.append(dict(values))
        meddle(store)

    assert not engine.commit("w", 0.0, persist=persist)
    return engine, persisted


@pytest.mark.parametrize(
    "meddle",
    [
        lambda store: store.invalidate(DEP, "bad"),
        lambda store: store.commit(("1", "y"), 0.0, at=0.0, source_op_id="intruder"),
    ],
    ids=["invalidates", "writes"],
)
def test_b2_a_store_change_during_persist_ends_ambiguous_never_retried(meddle):
    engine, persisted = meddling_engine(meddle)
    assert persisted == [{X: 2.0}]
    assert engine.status("w") == "ambiguous"
    assert "persisted but not stored" in engine.failure_reason("w")
    assert engine.status("r") == "blocked"
    assert engine.store.value(X) is None
    with pytest.raises(ValueError, match="not awaiting commit"):
        engine.commit("w", 0.0, persist=persisted.append)
    assert len(persisted) == 1
    assert engine.drain_unsuccessful() == ["w", "r"]
    assert set(engine.counts()) <= UNSUCCESSFUL


def test_i4_planned_destinations_are_part_of_the_op():
    (planned,) = plan_from_calls(["0"], [TaskCall("Publishing")], {"Publishing": Publishing}).ops
    assert planned.output_writes == ((FREQ, (("0", FREQ), ("0", CW))),)
    assert planned.to_json()["output_writes"] == [[FREQ, [("0", FREQ), ("0", CW)]]]
    with pytest.raises(ValueError, match="output writes must be declared writes"):
        op("bad", ["0"], writes=[X], output_writes=(("x", (("0", "y"),)),))


def test_i1_a_derived_id_is_reserved_even_after_pruning():
    pruned = ParamStore(max_history_per_key=1)
    seeded, _ = pruned.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="seed")
    assert seeded.task_id == "" and task_id_of(seeded) == "seed#1"
    assert pruned.has_task_id("seed#1")
    pruned.commit(("1", FREQ), 7.0, at=0.0, source_op_id="later")
    assert pruned.record(("1", FREQ), 1) is None
    assert pruned.has_task_id("seed#1") and pruned.has_task_id("later#2")


def test_i1_a_pruned_record_keeps_its_id_reserved():
    store = ParamStore(max_history_per_key=1)
    store.commit(X, 1.0, at=0.0, source_op_id="a", task_id="old")
    store.commit(X, 2.0, at=1.0, source_op_id="b", task_id="new")
    assert [r.task_id for r in store.history(X)] == ["new"]
    assert store.has_task_id("old")
