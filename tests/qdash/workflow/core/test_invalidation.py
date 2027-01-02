"""What keeps an op from running: an explicitly invalidated input, never an ordinary new value.

A calibration that overwrites a parameter leaves what was computed from the old value usable and
on record as such. Only ``ParamStore.invalidate`` (an unverified write, an unreadable stored
value, an operator) makes a value unusable, for every op alike.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.core import HardwareProfile
from qdash.workflow.core.operation import Batch
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.policy import BatchPolicy
from qdash.workflow.core.scheduler import Scheduler

from .helpers import complete, line_device, op

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.workflow.core.operation import ParamKey, TaskRun

FREQ, PULSE, ECHO = (("0", name) for name in ("frequency", "pulse", "echo"))


def stored(*keys: ParamKey) -> ParamStore:
    store = ParamStore()
    for key in keys:
        store.commit(key, 1.0, at=0.0)
    return store


def engine_for(ops: Iterable[TaskRun], store: ParamStore) -> Scheduler:
    engine = Scheduler(line_device(2, mux_size=1), HardwareProfile("p"), store=store)
    engine.submit(ops)
    return engine


def drain(engine: Scheduler, *, now: float = 0.0) -> list[str]:
    """Run everything the engine admits, each batch publishing new values; the order."""
    ran: list[str] = []
    while batches := engine.dispatch(BatchPolicy(), now):
        for batch in batches:
            now += 1.0
            ran += batch.op_ids
            complete(
                engine,
                batch,
                now,
                {run.op_id: dict.fromkeys(run.writes, 10.0 + now) for run in batch.ops},
            )
    return ran


def pulse() -> TaskRun:
    return op("pulse", ["0"], reads=[FREQ], writes=[PULSE])


def refine() -> TaskRun:
    """Starts from the stored frequency and calibrates it again."""
    return op("refine", ["0"], reads=[FREQ], writes=[FREQ])


def echo() -> TaskRun:
    return op("echo", ["0"], reads=[FREQ, PULSE], writes=[ECHO])


def test_a_refined_input_leaves_what_was_measured_from_the_old_one_usable() -> None:
    store = stored(FREQ)

    assert drain(engine_for([pulse(), refine(), echo()], store)) == ["pulse", "refine", "echo"]

    measured, derived = store.current(PULSE), store.current(ECHO)
    assert measured is not None and measured.invalidated_by is None
    assert derived is not None and derived.invalidated_by is None
    # The echo read the refined frequency, but its pulse was measured at the old one.
    assert store.ancestry(PULSE) == {FREQ: 1}
    assert store.ancestry(ECHO) == {FREQ: 1, PULSE: 1}


@pytest.mark.parametrize("measuring", [echo(), refine()], ids=["reader", "self-refining"])
def test_an_invalidated_input_blocks_every_op_until_it_is_stored_again(measuring: TaskRun) -> None:
    store = stored(FREQ, PULSE)
    store.invalidate(FREQ, by="a lost write")
    engine = engine_for([measuring], store)

    refused = engine.can_admit(Batch("b", (measuring,)), 1.0)
    assert (refused.ok, refused.reason) == (False, f"{measuring.op_id}: stale_input")
    assert drain(engine, now=1.0) == []
    assert engine.unfinished_reason(measuring.op_id) == (
        "input parameter invalidated: frequency@0 (by a lost write)"
    )

    store.commit(FREQ, 2.0, at=2.0)
    assert drain(engine, now=2.0) == [measuring.op_id]


def test_an_invalidated_input_blocks_what_reads_anything_computed_from_it() -> None:
    store = stored(FREQ)
    assert drain(engine_for([pulse()], store)) == ["pulse"]
    store.commit(FREQ, 2.0, at=2.0)
    # Whichever version of the frequency the pulse was computed from.
    assert store.invalidate(FREQ, by="operator") == (FREQ, PULSE)
    use = op("use", ["0"], reads=[PULSE])

    engine = engine_for([use], store)
    assert drain(engine, now=3.0) == []
    assert engine.unfinished_reason("use") == "input parameter invalidated: pulse@0 (by operator)"


def test_a_key_never_recorded_is_held_invalid_only_when_asked() -> None:
    store = ParamStore()
    # Computed while the frequency had no stored value.
    store.commit(PULSE, 0.1, at=1.0, dependency_versions={FREQ: 0})
    assert store.invalidate(FREQ, by="operator") == () and store.current(FREQ) is None

    assert store.invalidate(FREQ, by="unreadable", create_if_missing=True) == (FREQ, PULSE)
    assert store.invalidate(FREQ, by="again", create_if_missing=True) == ()

    held = store.current(FREQ)
    assert held is not None and held.invalidated_by == "unreadable"
    assert (store.value(FREQ), store.version(FREQ)) == (None, 1)
    assert store.validate_snapshot([FREQ], 1.0).invalidated == (FREQ,)
    # Any record committed later replaces it, that of a deleted value too.
    for version, value in enumerate((None, 5.0), start=2):
        fresh = store.commit(FREQ, value, at=2.0)
        assert fresh.version == version and fresh.is_valid(2.0)


@pytest.mark.parametrize("measuring", [pulse(), refine()], ids=["reader", "self-refining"])
def test_an_input_found_unreadable_after_binding_withdraws_the_op(measuring: TaskRun) -> None:
    store = ParamStore()
    engine, batch = engine_for([measuring], store), Batch("b", (measuring,))
    # Bound while the frequency had no record: finding an unreadable one is a change.
    engine.admit(batch, 1.0)
    assert engine.batch_bound_inputs_valid("b", 1.0)
    store.invalidate(FREQ, by="unreadable", create_if_missing=True)
    assert engine.batch_inputs_changed("b") and not engine.batch_bound_inputs_valid("b", 1.0)

    engine.cancel("b", 1.0)
    assert drain(engine, now=1.0) == []
    store.commit(FREQ, 2.0, at=2.0)
    assert drain(engine, now=2.0) == [measuring.op_id]


@pytest.mark.parametrize("change", ["overwritten", "invalidated"])
def test_an_input_changed_after_binding_is_detected(change: str) -> None:
    store = stored(FREQ)
    measuring = pulse()
    engine, batch = engine_for([measuring], store), Batch("b", (measuring,))
    engine.admit(batch, 0.0)
    assert engine.batch_bound_inputs_valid("b", 0.0)
    if change == "overwritten":
        store.commit(FREQ, 1.0, at=0.5)
    else:
        store.invalidate(FREQ, by="someone")

    assert engine.batch_inputs_changed("b") and not engine.batch_bound_inputs_valid("b", 1.0)
    complete(engine, batch, 1.0)
    assert [e.op_ids for e in engine.events.of_kind("stale_inputs")] == [("pulse",)]


@pytest.mark.parametrize("unreadable", ["first", "fallback"])
def test_an_unreadable_name_blocks_only_an_input_that_is_looked_up_by_it(unreadable: str) -> None:
    first, fallback = ("0", "a"), ("0", "b")
    bad, good = (first, fallback) if unreadable == "first" else (fallback, first)
    store = stored(good)
    store.invalidate(bad, by="unreadable", create_if_missing=True)
    reader = op("x", ["0"], reads=[first, fallback], alternatives=((first, fallback),))

    assert drain(engine_for([reader], store)) == (["x"] if unreadable == "fallback" else [])


A, B, C, D = (("0", name) for name in "abcd")


def chain() -> ParamStore:
    """A@1 -> B@1 -> C@1, and D@1 apart."""
    store = stored(A, D)
    store.commit(B, 2.0, at=1.0, dependency_versions={A: 1})
    store.commit(C, 3.0, at=2.0, dependency_versions={B: 1})
    return store


def invalid(store: ParamStore) -> set[ParamKey]:
    return set(store.validate_snapshot(store.keys(), 10.0).invalidated)


def test_a_replaced_value_in_between_still_links_a_result_to_what_it_came_from() -> None:
    store = chain()
    store.commit(B, 2.5, at=3.0)
    assert store.ancestry(C) == {A: 1, B: 1}

    store.invalidate(A, by="operator")

    assert invalid(store) == {A, C}
    use = op("use", ["0"], reads=[C])
    engine = engine_for([use, op("other", ["1"], reads=[B])], store)
    assert drain(engine, now=4.0) == ["other"]
    assert engine.unfinished_reason("use") == "input parameter invalidated: c@0 (by operator)"


def test_a_result_is_not_linked_to_what_only_the_replacement_came_from() -> None:
    store = chain()
    store.commit(B, 2.5, at=3.0, dependency_versions={D: 1})

    store.invalidate(D, by="operator")

    assert invalid(store) == {D, B}
    assert drain(engine_for([op("use", ["0"], reads=[C])], store), now=4.0) == ["use"]


def test_a_recalibrated_result_is_no_longer_linked_to_its_old_ancestors() -> None:
    store = chain()
    store.commit(C, 3.5, at=3.0, dependency_versions={D: 1})
    store.invalidate(A, by="operator")
    assert invalid(store) == {A, B}


def measure(store: ParamStore, on_failure: str = "stop") -> tuple[Scheduler, Batch]:
    """``measure`` reads B and is under way; ``use`` waits for the C it publishes."""
    measuring = op("measure", ["0"], reads=[B], writes=[C], on_failure=on_failure)
    engine = engine_for([measuring, op("use", ["0"], reads=[C])], store)
    batch = Batch("m", (measuring,))
    engine.admit(batch, 3.0)
    return engine, batch


def replace_b(store: ParamStore) -> None:
    store.commit(B, 9.0, at=3.5)


@pytest.mark.parametrize("source", [A, B], ids=["ancestor", "input"])
@pytest.mark.parametrize("replaced", ["never", "before", "after"])
@pytest.mark.parametrize("on_failure", ["stop", "continue"])
def test_an_input_invalidated_during_a_measurement_voids_what_it_publishes(
    source: ParamKey, replaced: str, on_failure: str
) -> None:
    store = chain()
    engine, batch = measure(store, on_failure)
    if replaced == "before":
        # As a write never acknowledged lands: read as a new version, then held invalid.
        replace_b(store)
    store.invalidate(source, by="a lost write")
    if replaced == "after":
        replace_b(store)
    complete(engine, batch, 4.0, {"measure": {C: 7.0}})

    assert engine.status("measure") == "failed" and engine.revoked("measure")
    assert engine.failure_reason("measure") == (
        "input parameter invalidated during measurement (by a lost write)"
    )
    record = store.current(C)
    assert record is not None and (record.value, record.version) == (7.0, 2)
    assert store.ancestry(C) == {A: 1, B: 1}
    assert record.invalidated_by == "a lost write"
    # Never measured again, and what it published is read by nobody, whatever follows it.
    assert drain(engine, now=5.0) == []
    if on_failure == "stop":
        assert engine.status("use") == "skipped"
        return
    assert engine.unfinished_reason("use") == "input parameter invalidated: c@0 (by a lost write)"
    store.commit(C, 8.0, at=6.0)
    assert drain(engine, now=6.0) == ["use"]


def test_an_input_overwritten_during_a_measurement_leaves_what_it_publishes_valid() -> None:
    store = chain()
    engine, batch = measure(store)
    replace_b(store)
    complete(engine, batch, 4.0)

    assert [e.op_ids for e in engine.events.of_kind("stale_inputs")] == [("measure",)]
    assert invalid(store) == set()
    assert drain(engine, now=5.0) == ["use"]


def test_an_input_first_found_unreadable_during_a_measurement_voids_what_it_publishes() -> None:
    store = ParamStore()
    measuring = op("measure", ["0"], reads=[B], writes=[C])
    engine, batch = engine_for([measuring], store), Batch("m", (measuring,))
    engine.admit(batch, 0.0)
    store.invalidate(B, by="unreadable", create_if_missing=True)
    complete(engine, batch, 1.0)
    assert invalid(store) == {B, C}


def test_a_measurement_of_a_new_version_is_not_voided_by_an_old_invalidation() -> None:
    store = chain()
    store.invalidate(B, by="operator")
    store.commit(B, 9.0, at=2.5)
    engine, batch = measure(store)
    complete(engine, batch, 4.0)
    assert invalid(store) == set()


def test_invalidating_a_value_published_as_invalid_reaches_its_older_dependents() -> None:
    store = chain()
    store.invalidate(D, by="drift")
    store.commit(B, 2.5, at=3.0, dependency_versions={D: 1})
    assert invalid(store) == {D, B}
    assert store.invalidate(B, by="operator") == (C,)


@pytest.mark.parametrize("writes", [[B], [B, C]], ids=["itself", "itself and another"])
@pytest.mark.parametrize("source", [A, B], ids=["ancestor", "input"])
@pytest.mark.parametrize("landed", [False, True])
def test_a_replaced_input_invalidated_during_its_measurement_voids_every_output(
    writes: list[ParamKey], source: ParamKey, landed: bool
) -> None:
    store = chain()
    refining = op("refine", ["0"], reads=[B], writes=writes)
    users = [op(f"use_{name}", [site], reads=[(site, name)]) for site, name in writes]
    engine, batch = engine_for([refining, *users], store), Batch("r", (refining,))
    engine.admit(batch, 3.0)
    if landed:
        replace_b(store)
    store.invalidate(source, by="a lost write")
    complete(engine, batch, 4.0, {"refine": dict.fromkeys(writes, 7.0)})

    assert engine.status("refine") == "failed" and engine.revoked("refine")
    for key in writes:
        record = store.current(key)
        assert record is not None
        assert (record.value, record.invalidated_by) == (7.0, "a lost write")
        assert not store.ancestry(key).keys() & set(writes)
    assert drain(engine, now=5.0) == []
    assert {engine.status(user.op_id) for user in users} == {"skipped"}

    for key in writes:
        store.commit(key, 8.0, at=6.0)
    again = engine_for(users, store)
    assert sorted(drain(again, now=6.0)) == sorted(user.op_id for user in users)


def test_a_replacement_measured_without_the_invalidated_value_is_valid() -> None:
    store = chain()
    fresh = op("fresh", ["0"], reads=[D], writes=[B])
    engine, batch = engine_for([fresh], store), Batch("f", (fresh,))
    engine.admit(batch, 3.0)
    store.invalidate(B, by="a lost write")
    complete(engine, batch, 4.0)
    assert store.is_valid(B, 5.0)
    assert invalid(store) == {C}


def test_a_measurement_that_publishes_nothing_fails_on_an_invalidated_input_too() -> None:
    store = chain()
    checking = op("check", ["0"], reads=[B])
    engine, batch = engine_for([checking], store), Batch("k", (checking,))
    engine.admit(batch, 3.0)
    store.invalidate(A, by="operator")
    complete(engine, batch, 4.0)
    assert (engine.status("check"), engine.revoked("check")) == ("failed", True)


def test_a_refined_value_stays_linked_to_what_the_one_it_replaces_came_from() -> None:
    store = chain()
    assert drain(engine_for([op("refine", ["0"], reads=[B], writes=[B])], store), now=3.0)
    assert store.ancestry(B) == {A: 1}
    store.invalidate(A, by="operator")
    assert invalid(store) == {A, B, C}


def test_an_op_that_ended_keeps_no_ancestry() -> None:
    engine, batch = measure(chain())
    state = engine.state("measure")
    assert state is not None and state.bound_ancestry == {B: {A: 1}}
    complete(engine, batch, 4.0)
    assert state.bound_ancestry == {}


@pytest.mark.parametrize("revoked", [True, False])
def test_a_publishing_op_computes_its_ancestry_once(
    monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    store = chain()
    engine, batch = measure(store)
    store.invalidate(B if revoked else D, by="operator")
    computed_from, computed = ParamStore._computed_from, []

    def counting(self: ParamStore, *args: Any) -> dict[ParamKey, int]:
        computed.append(args)
        return computed_from(self, *args)

    monkeypatch.setattr(ParamStore, "_computed_from", counting)
    complete(engine, batch, 4.0)

    assert engine.revoked("measure") is revoked
    assert len(computed) == 1
