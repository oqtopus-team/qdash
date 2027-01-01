"""What a changed input voids, and how the op that calibrates a voided value again runs.

Provenance (every input a value was computed from) is kept apart from validity (the inputs
whose change voids it), and an op that writes a parameter it reads may start from an
invalidated value of it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.workflow.core import HardwareProfile, PlanBuilder, TaskCall, TaskSpec
from qdash.workflow.core.operation import Batch
from qdash.workflow.core.parameters import ParamStore
from qdash.workflow.core.policy import BatchPolicy
from qdash.workflow.core.scheduler import OpOutcome, Scheduler

from .helpers import complete, line_device, op

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from qdash.workflow.core.operation import ParamKey, TaskRun

FREQ, READOUT, AMP, PULSE, ECHO = (
    ("0", name) for name in ("frequency", "readout", "amplitude", "pulse", "echo")
)


def stored(*keys: ParamKey, ttl_s: float | None = None) -> ParamStore:
    store = ParamStore()
    for key in keys:
        store.commit(key, 1.0, at=0.0, source_op_id="database", ttl_s=ttl_s)
    return store


def engine_for(ops: Iterable[TaskRun], store: ParamStore) -> Scheduler:
    engine = Scheduler(line_device(2, mux_size=1), HardwareProfile("p"), store=store)
    engine.submit(ops)
    return engine


def drain(
    engine: Scheduler,
    outputs: Mapping[str, Mapping[ParamKey, Any]] | None = None,
    *,
    now: float = 0.0,
) -> list[str]:
    """Run everything the engine admits, each batch publishing new values; the order."""
    ran: list[str] = []
    while batches := engine.dispatch(BatchPolicy(), now):
        for batch in batches:
            now += 1.0
            ran += batch.op_ids
            fresh = {o.op_id: dict.fromkeys(o.writes, 10.0 + now) for o in batch.ops}
            complete(engine, batch, now, {**fresh, **(outputs or {})})
    return ran


def pulse(
    op_id: str = "pulse", validity: Collection[ParamKey] | None = (READOUT,), **fields: Any
) -> TaskRun:
    return op(
        op_id,
        ["0"],
        reads=[FREQ, READOUT],
        writes=[PULSE],
        validity_inputs=None if validity is None else tuple((key,) for key in validity),
        **fields,
    )


def refine(**fields: Any) -> TaskRun:
    return op("refine", ["0"], reads=[FREQ], writes=[FREQ], **fields)


def echo(op_id: str = "echo") -> TaskRun:
    return op(op_id, ["0"], reads=[FREQ, PULSE], writes=[ECHO])


# The store


def commit_pulse(store: ParamStore, validity: Collection[ParamKey] | None) -> None:
    store.commit_many(
        {PULSE: 0.1, AMP: 0.2},
        at=1.0,
        source_op_id="pulse",
        dependency_versions={FREQ: 1, READOUT: 1},
        validity_dependencies=validity,
    )


def test_a_provenance_only_input_is_recorded_but_voids_nothing() -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, [READOUT])

    _, hit = store.commit(FREQ, 2.0, at=2.0, source_op_id="refine")

    assert hit == ()
    for key in (PULSE, AMP):
        record = store.current(key)
        assert record is not None and record.is_valid(3.0)
        assert dict(record.dependency_versions) == {FREQ: 1, READOUT: 1}
        assert record.validity_dependencies == {READOUT}
    # Both outputs still go with the input their validity depends on.
    _, hit = store.commit(READOUT, 2.0, at=3.0, source_op_id="readout")
    assert set(hit) == {PULSE, AMP}


def test_every_input_voids_an_output_unless_told_otherwise() -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, None)

    record = store.current(PULSE)
    assert record is not None and record.validity_dependencies is None
    _, hit = store.commit(FREQ, 2.0, at=2.0, source_op_id="refine")
    assert set(hit) == {PULSE, AMP}


def test_a_value_written_again_is_voided_by_its_new_dependencies_only() -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, None)
    commit_pulse(store, [READOUT])
    assert store.commit(FREQ, 2.0, at=2.0, source_op_id="refine")[1] == ()
    commit_pulse(store, [FREQ])
    assert store.commit(READOUT, 2.0, at=3.0, source_op_id="readout")[1] == ()


@pytest.mark.parametrize(
    ("value", "relabeled", "voided"),
    [(1.0, False, False), (1.0, True, True), (1.5, False, True)],
    ids=["same-value", "same-number-in-another-unit", "new-value"],
)
def test_a_confirmed_value_voids_nothing_and_another_unit_does(
    value: float, relabeled: bool, voided: bool
) -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, [READOUT])
    for key in (FREQ, READOUT):
        store.commit_many(
            {key: value},
            at=2.0,
            source_op_id="database",
            tolerance=0.0,
            relabeled=[key] if relabeled else [],
        )
        # Whatever happens to the frequency, it is provenance alone.
        assert store.is_valid(PULSE, 3.0) is (key == FREQ or not voided)


def test_an_explicit_invalidation_follows_validity_only() -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, [READOUT])
    assert store.invalidate(FREQ, by="operator") == (FREQ,)
    assert set(store.invalidate(READOUT, by="operator")) == {READOUT, PULSE, AMP}


# The scheduler


def test_a_refined_input_leaves_what_it_does_not_void_usable() -> None:
    store = stored(FREQ, READOUT)
    engine = engine_for([pulse(), refine(), echo()], store)

    assert drain(engine) == ["pulse", "refine", "echo"]
    record = store.current(PULSE)
    assert record is not None and dict(record.dependency_versions) == {FREQ: 1, READOUT: 1}
    assert store.version(FREQ) == 2


@pytest.mark.parametrize("validity", [None, (FREQ,)], ids=["default", "declared"])
def test_a_changed_input_that_voids_the_pulse_blocks_its_reader_and_says_why(
    validity: tuple[ParamKey, ...] | None,
) -> None:
    store = stored(FREQ, READOUT)
    engine = engine_for([pulse(validity=validity), refine(), echo()], store)

    assert drain(engine) == ["pulse", "refine"]
    assert engine.status("echo") == "ready"
    assert engine.unfinished_reason("echo") == "input parameter invalidated: pulse@0 (by refine)"


def test_a_provenance_only_input_must_itself_be_valid() -> None:
    store = stored(FREQ, READOUT)
    store.invalidate(FREQ, by="drift")
    engine = engine_for([pulse()], store)

    assert drain(engine) == []
    assert engine.unfinished_reason("pulse") == (
        "input parameter invalidated: frequency@0 (by drift)"
    )


@pytest.mark.parametrize("change", ["overwritten", "invalidated"])
def test_a_provenance_only_input_changed_while_running_is_still_detected(change: str) -> None:
    store = stored(FREQ, READOUT)
    measuring = pulse()
    engine = engine_for([measuring], store)
    engine.admit(Batch("b", (measuring,)), 0.0)
    assert engine.batch_bound_inputs_valid("b", 0.0)
    if change == "overwritten":
        store.commit(FREQ, 2.0, at=0.5, source_op_id="someone")
    else:
        store.invalidate(FREQ, by="someone")

    assert engine.batch_inputs_changed("b") and not engine.batch_bound_inputs_valid("b", 1.0)
    complete(engine, Batch("b", (measuring,)), 1.0)
    assert [e.op_ids for e in engine.events.of_kind("stale_inputs")] == [("pulse",)]


def rabi(**fields: Any) -> TaskRun:
    """Starts from the stored amplitude and calibrates it again."""
    fields.setdefault("writes", [AMP, PULSE])
    return op("rabi", ["0"], reads=[AMP, READOUT], **fields)


def test_a_calibration_starts_from_the_invalidated_value_it_replaces() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="readout")
    use = op("use", ["0"], reads=[AMP, PULSE])
    recalibrate = rabi()
    engine = engine_for([recalibrate, use], store)
    assert engine.unfinished_reason("rabi") == "left ready when execution stopped"

    # Not withdrawn by the check right before the hardware either.
    engine.admit(Batch("b", (recalibrate,)), 1.0)
    assert engine.batch_bound_inputs_valid("b", 1.0)
    complete(engine, Batch("b", (recalibrate,)), 2.0)

    assert not engine.events.of_kind("stale_inputs")
    assert store.is_valid(AMP, 3.0) and store.is_valid(PULSE, 3.0)
    assert drain(engine, now=3.0) == ["use"]


def test_a_start_value_changed_while_recalibrating_is_still_detected() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="readout")
    recalibrate = rabi()
    engine = engine_for([recalibrate], store)
    engine.admit(Batch("b", (recalibrate,)), 1.0)
    store.commit(AMP, 3.0, at=1.0, source_op_id="someone")
    assert engine.batch_inputs_changed("b")

    engine.cancel("b", 1.0)
    engine.admit(Batch("c", (recalibrate,)), 1.0)
    assert not engine.batch_inputs_changed("c")
    # Valid when it was bound this time: invalidating it is a change.
    store.invalidate(AMP, by="someone")
    assert engine.batch_inputs_changed("c")


@pytest.mark.parametrize(
    ("measuring", "voided"),
    [
        (rabi(writes=[], update_params=False), AMP),
        (rabi(), READOUT),
        (rabi(writes=[PULSE]), AMP),
    ],
    ids=["measures-only", "another-input", "not-written"],
)
def test_only_a_value_the_op_replaces_may_be_invalid(measuring: TaskRun, voided: ParamKey) -> None:
    store = stored(AMP, READOUT)
    store.invalidate(voided, by="drift")
    engine = engine_for([measuring], store)

    assert not engine.can_admit(Batch("b", (measuring,)), 1.0)
    assert drain(engine) == []
    assert engine.unfinished_reason("rabi") == (
        f"input parameter invalidated: {voided[1]}@0 (by drift)"
    )


@pytest.mark.parametrize("invalidated", [False, True])
def test_an_expired_value_never_starts_a_calibration(invalidated: bool) -> None:
    store = stored(AMP, READOUT, ttl_s=5.0)
    if invalidated:
        store.invalidate(AMP, by="drift")
    recalibrate = rabi()
    engine = engine_for([recalibrate], store)

    assert engine.can_admit(Batch("b", (recalibrate,)), 1.0)
    refused = engine.can_admit(Batch("b", (recalibrate,)), 6.0)
    assert (refused.ok, refused.reason) == (False, "rabi: stale_input")


def test_an_invalidated_value_left_unreplaced_voids_what_was_measured_from_it() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="drift")
    recalibrate = rabi(optional_writes=frozenset({AMP, PULSE}))
    engine = engine_for([recalibrate, op("use", ["0"], reads=[PULSE])], store)

    assert drain(engine, {"rabi": {PULSE: 2.0}}) == ["rabi"]
    assert engine.status("rabi") == "succeeded"
    assert engine.unfinished_reason("use") == "input parameter invalidated: pulse@0 (by drift)"


def test_a_value_replaced_meanwhile_does_not_restore_what_was_measured_from_the_old_one() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="drift")
    recalibrate = rabi(optional_writes=frozenset({AMP, PULSE}))
    engine = engine_for([recalibrate, op("use", ["0"], reads=[PULSE])], store)
    engine.admit(Batch("b", (recalibrate,)), 1.0)
    # Another op calibrates the amplitude while this one measures from the voided value.
    store.commit(AMP, 3.0, at=1.5, source_op_id="someone")
    complete(engine, Batch("b", (recalibrate,)), 2.0, {"rabi": {PULSE: 2.0}})

    pulse_record = store.current(PULSE)
    assert pulse_record is not None and pulse_record.invalidated_by == "drift"
    assert pulse_record.dependency_versions[AMP] == 1
    assert store.is_valid(AMP, 3.0)
    assert drain(engine, now=3.0) == []
    assert engine.unfinished_reason("use") == "input parameter invalidated: pulse@0 (by drift)"


@pytest.mark.parametrize("voided_before", [False, True])
def test_an_unverified_value_never_starts_a_calibration(voided_before: bool) -> None:
    store = stored(AMP, READOUT)
    if voided_before:
        store.invalidate(AMP, by="drift")
    store.invalidate(AMP, by="a lost write", unverified=True)
    recalibrate = rabi()
    engine = engine_for([recalibrate], store)

    assert not engine.can_admit(Batch("b", (recalibrate,)), 1.0)
    assert drain(engine) == []
    assert engine.unfinished_reason("rabi") == (
        "input parameter invalidated: amplitude@0 (by a lost write)"
    )
    # Calibrated or stored again, it is a value like any other.
    store.commit(AMP, 2.0, at=1.0, source_op_id="database")
    assert drain(engine, now=1.0) == ["rabi"]


def test_what_was_computed_from_an_unverified_value_is_only_out_of_date() -> None:
    store = stored(FREQ, READOUT)
    commit_pulse(store, None)
    store.invalidate(FREQ, by="a lost write", unverified=True)

    frequency, derived = store.current(FREQ), store.current(PULSE)
    assert frequency is not None and frequency.unverified
    assert derived is not None and not derived.unverified
    assert derived.invalidated_by == "a lost write"


def test_an_unverified_value_never_seen_before_is_not_taken_for_a_missing_one() -> None:
    store = stored(READOUT)
    # Computed while the frequency had no stored value.
    store.commit(PULSE, 0.1, at=1.0, source_op_id="p", dependency_versions={FREQ: 0})
    assert store.invalidate(FREQ, by="operator") == () and store.current(FREQ) is None

    assert store.invalidate(FREQ, by="unreadable", unverified=True) == (FREQ, PULSE)

    held = store.current(FREQ)
    assert held is not None and held.unverified and held.invalidated_by == "unreadable"
    assert (store.value(FREQ), store.version(FREQ)) == (None, 1)
    assert store.validate_snapshot([FREQ], 1.0).invalidated == (FREQ,)
    # Any record committed later replaces it, that of a deleted value too.
    for version, value in enumerate((None, 5.0), start=2):
        fresh, _ = store.commit(FREQ, value, at=2.0, source_op_id="database")
        assert fresh.version == version and fresh.is_valid(2.0) and not fresh.unverified


@pytest.mark.parametrize("task", ["reader", "calibration"])
def test_an_op_waits_for_a_readable_value_of_an_input_never_seen_before(task: str) -> None:
    store = stored(READOUT)
    measuring = rabi() if task == "calibration" else rabi(writes=[PULSE])
    engine = engine_for([measuring], store)
    batch = Batch("b", (measuring,))
    # Bound while the amplitude had no record: finding it unreadable is a change.
    engine.admit(batch, 1.0)
    store.invalidate(AMP, by="unreadable", unverified=True)
    assert engine.batch_inputs_changed("b") and not engine.batch_bound_inputs_valid("b", 1.0)
    engine.cancel("b", 1.0)

    assert not engine.can_admit(batch, 1.0) and drain(engine, now=1.0) == []
    assert engine.unfinished_reason("rabi") == (
        "input parameter invalidated: amplitude@0 (by unreadable)"
    )
    store.commit(AMP, 2.0, at=2.0, source_op_id="database")
    assert drain(engine, now=2.0) == ["rabi"]


@pytest.mark.parametrize("unreadable", ["first", "fallback"])
def test_an_unreadable_name_blocks_only_an_input_that_is_looked_up_by_it(unreadable: str) -> None:
    first, fallback = ("0", "a"), ("0", "b")
    bad, good = (first, fallback) if unreadable == "first" else (fallback, first)
    store = stored(good)
    store.invalidate(bad, by="unreadable", unverified=True)
    reader = op("x", ["0"], reads=[first, fallback], alternatives=((first, fallback),))

    assert drain(engine_for([reader], store)) == (["x"] if unreadable == "fallback" else [])


def test_a_start_value_found_unverified_after_binding_is_a_change() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="drift")
    recalibrate = rabi()
    engine = engine_for([recalibrate], store)
    engine.admit(Batch("b", (recalibrate,)), 1.0)
    assert engine.batch_bound_inputs_valid("b", 1.0)

    store.invalidate(AMP, by="unreadable", unverified=True)
    assert engine.batch_inputs_changed("b") and not engine.batch_bound_inputs_valid("b", 1.0)


def test_a_failed_recalibration_releases_nothing() -> None:
    store = stored(AMP, READOUT)
    store.invalidate(AMP, by="drift")
    recalibrate = rabi()
    engine = engine_for([recalibrate, op("use", ["0"], reads=[AMP])], store)
    engine.admit(Batch("b", (recalibrate,)), 1.0)
    engine.complete_batch("b", {"rabi": OpOutcome("failed", error="no fit")}, 2.0)

    assert engine.status("use") == "skipped"
    assert not store.is_valid(AMP, 3.0)


# The plan


def plan_digest(
    validity: tuple[tuple[str, ...], ...] | None, site: str = "0"
) -> tuple[tuple[tuple[ParamKey, ...], ...] | None, str]:
    reads = tuple(dict.fromkeys(("frequency", "readout", *(r for g in validity or () for r in g))))
    spec = TaskSpec("Pulse", reads=reads, writes=("pulse",), validity_inputs=validity)
    builder = PlanBuilder("p")
    add = builder.add_2q if "-" in site else builder.add_1q
    plan = add("s", [site], [TaskCall("Pulse")]).build([spec])
    [lowered] = plan.ops
    assert ("validity_inputs" in lowered.to_json()) is (validity is not None)
    return lowered.validity_inputs, plan.digest


def test_a_plan_resolves_validity_inputs_on_each_site() -> None:
    every, declared = plan_digest(None), plan_digest((("readout",),))
    assert (every[0], declared[0]) == (None, ((READOUT,),))
    assert plan_digest(())[0] == ()
    assert every[1] != declared[1]
    assert plan_digest((("readout", "frequency"),))[0] == ((READOUT, FREQ),)
    # One name on both qubits is two inputs, not one looked up on either.
    both = plan_digest((("qubits.drive",),), "0-1")[0]
    assert both == ((("0", "drive"),), (("1", "drive"),))


def test_validity_inputs_must_be_reads() -> None:
    with pytest.raises(ValueError, match="validity inputs must be declared reads"):
        op("x", ["0"], reads=[FREQ], validity_inputs=((READOUT,),))


@pytest.mark.parametrize("direct", [True, False], ids=["b-present", "b-absent"])
def test_a_shared_fallback_name_voids_only_through_the_input_that_read_it(direct: bool) -> None:
    """``a`` is provenance-only as its own input and the fallback of ``b``, which is not."""
    a, b = ("0", "a"), ("0", "b")
    spec = TaskSpec(
        "Derive",
        reads=("a", "b"),
        read_groups=(("a",), ("b", "a")),
        writes=("c",),
        validity_inputs=(("b", "a"),),
    )
    plan = PlanBuilder("p").add_1q("s", ["0"], [TaskCall("Derive")]).build([spec])

    def voids(changed: ParamKey) -> bool:
        store = stored(*([a, b] if direct else [a]))
        engine = engine_for(plan.ops, store)
        assert drain(engine) == ["s:Derive@0"]
        derived = store.current(("0", "c"))
        assert derived is not None
        assert dict(derived.dependency_versions) == {a: 1, b: 1 if direct else 0}
        return ("0", "c") in store.commit(changed, 7.0, at=5.0, source_op_id="x")[1]

    assert voids(a) is not direct
    # Also when ``b`` is stored for the first time: it is what the task would read now.
    assert voids(b)
