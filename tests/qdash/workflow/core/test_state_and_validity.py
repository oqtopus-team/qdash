"""Versioned store commits, invalidation, TTL and snapshot validity."""

from __future__ import annotations

import math

import pytest

from qdash.workflow.core.dependencies import DependencyTracker, derive_rw_dependencies
from qdash.workflow.core.operation import BARRIER_TASK
from qdash.workflow.core.parameters import ParamStore

from .helpers import op

FREQ = ("0", "qubit_frequency")
RABI = ("0", "rabi_amplitude")
HPI = ("0", "hpi_amplitude")


def chain_store(tolerance: float | None = None) -> ParamStore:
    store = ParamStore()
    store.commit(FREQ, 5.0, at=0.0, source_op_id="f")
    store.commit(RABI, 0.3, at=1.0, source_op_id="r", dependency_versions={FREQ: 1})
    store.commit(
        HPI, 0.15, at=2.0, source_op_id="h", dependency_versions={RABI: 1}, tolerance=tolerance
    )
    return store


def test_commits_are_versioned_and_keep_the_current_record():
    store = ParamStore()
    first, _ = store.commit(FREQ, 5.0, at=0.0, source_op_id="a", ttl_s=10.0)
    second, _ = store.commit(FREQ, 5.1, at=3.0, source_op_id="b")
    assert (first.version, second.version) == (1, 2)
    assert first.expires_at == 10.0
    assert second.expires_at is None
    assert store.version(FREQ) == 2
    assert store.value(FREQ) == 5.1
    assert store.current(FREQ) == second and second.source_op_id == "b"
    assert store.version(("9", "missing")) == 0


def test_ttl_expiry_bounds_validity():
    store = ParamStore()
    store.commit(FREQ, 5.0, at=10.0, source_op_id="a", ttl_s=5.0)
    assert not store.is_valid(FREQ, 9.0)
    assert store.is_valid(FREQ, 10.0)
    assert store.is_valid(FREQ, 14.999)
    assert not store.is_valid(FREQ, 15.0)


def test_overwrite_beyond_tolerance_invalidates_dependents_transitively():
    store = chain_store()
    _, hit = store.commit(FREQ, 5.2, at=5.0, source_op_id="f2", tolerance=0.1)
    assert hit == (RABI, HPI)
    assert not store.is_valid(RABI, 6.0)
    record = store.current(HPI)
    assert record is not None
    assert record.invalidated_by == "f2"
    assert store.is_valid(FREQ, 6.0)


def test_overwrite_within_tolerance_keeps_dependents_valid():
    store = chain_store()
    _, hit = store.commit(FREQ, 5.05, at=5.0, source_op_id="f2", tolerance=0.1)
    assert hit == ()
    assert store.is_valid(HPI, 6.0)


def test_overwrite_without_tolerance_always_invalidates():
    store = chain_store()
    _, hit = store.commit(FREQ, 5.0, at=5.0, source_op_id="f2")
    assert hit == (RABI, HPI)


def test_recommit_of_a_dependent_clears_its_old_dependency_edge():
    store = chain_store()
    store.commit(RABI, 0.31, at=3.0, source_op_id="r2", dependency_versions={}, tolerance=1.0)
    _, hit = store.commit(FREQ, 9.0, at=4.0, source_op_id="f2")
    assert RABI not in hit


def test_read_modify_write_does_not_invalidate_itself():
    store = ParamStore()
    store.commit(FREQ, 5.0, at=0.0, source_op_id="a")
    record, hit = store.commit(
        FREQ, 5.3, at=1.0, source_op_id="ramsey", dependency_versions={FREQ: 1}
    )
    assert hit == ()
    assert store.is_valid(FREQ, 2.0)
    assert record.dependency_versions == {}


def test_explicit_invalidation_propagates_once():
    store = chain_store()
    assert store.invalidate(FREQ, by="operator") == (FREQ, RABI, HPI)
    assert store.invalidate(FREQ, by="operator") == ()
    assert store.invalidate(("x", "y"), by="operator") == ()


def test_validate_snapshot_reports_ratio_and_reasons():
    store = ParamStore()
    store.commit(FREQ, 5.0, at=0.0, source_op_id="a", ttl_s=10.0)
    store.commit(RABI, 0.3, at=0.0, source_op_id="b", dependency_versions={FREQ: 1})
    store.commit(HPI, 0.1, at=0.0, source_op_id="c")
    store.invalidate(HPI, by="drift")
    missing = ("0", "t1")
    early = store.validate_snapshot([FREQ, RABI, HPI, missing], at_time=5.0)
    assert early.ratio == pytest.approx(0.5)
    assert early.missing == (missing,)
    assert early.invalidated == (HPI,)
    late = store.validate_snapshot([FREQ, RABI], at_time=20.0)
    assert late.expired == (FREQ,)
    assert not late.valid
    assert store.validate_snapshot([], at_time=0.0).valid


def test_dependency_tracker_matches_batch_derivation_and_handles_barriers():
    k = ("0", "x")
    ops = [
        op("w", ["0"], writes=[k]),
        op("r", ["1"], reads=[k]),
        op("fence", [], task=BARRIER_TASK, roles=()),
        op("free", ["2"]),
        op("w2", ["0"], writes=[k]),
    ]
    batch = derive_rw_dependencies(ops)
    tracker = DependencyTracker()
    assert {o.op_id: tracker.add(o) for o in ops} == batch
    assert batch["fence"] == {"w", "r"}
    assert batch["free"] == {"fence"}
    assert batch["w2"] == {"fence", "w", "r"}
    assert tracker.writer_of(k) == "w2"


def test_commit_many_writes_siblings_without_invalidating_each_other():
    freq, amp, derived = ("0", "qubit_frequency"), ("0", "control_amplitude"), ("0", "z")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="bring_up")
    store.commit(amp, 0.1, at=0.0, source_op_id="bring_up")
    store.commit(derived, 1.0, at=0.5, source_op_id="p", dependency_versions={freq: 1})
    records, hit = store.commit_many(
        {freq: 5.5, amp: 0.2},
        at=1.0,
        source_op_id="chevron",
        dependency_versions={freq: 1, amp: 1, ("0", "readout"): 3},
    )
    assert records[freq].dependency_versions == {("0", "readout"): 3}
    assert records[amp].dependency_versions == {("0", "readout"): 3}
    assert store.is_valid(freq, 2.0)
    assert store.is_valid(amp, 2.0)
    assert hit == (derived,)
    assert not store.is_valid(derived, 2.0)


def test_a_commit_never_invalidates_its_own_outputs_through_a_dependency_cycle():
    freq, rabi, t2 = ("0", "qubit_frequency"), ("0", "rabi_amplitude"), ("0", "t2_star")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="chevron")
    store.commit(rabi, 0.5, at=1.0, source_op_id="rabi", dependency_versions={freq: 1})
    records, hit = store.commit_many(
        {freq: 5.01, t2: 20.0},
        at=2.0,
        source_op_id="ramsey",
        dependency_versions={freq: 1, rabi: 1},
    )
    assert hit == (rabi,)
    assert not store.is_valid(rabi, 3.0)
    for key in (freq, t2):
        record = store.current(key)
        assert record is not None and record.invalidated_by is None
    assert records[freq].dependency_versions == {rabi: 1}


def _graph() -> ParamStore:
    """X -> A -> Y -> B, and A -> C -> D (each arrow: the right depends on the left)."""
    x, a, y, b, c, d = (("0", n) for n in "xaybcd")
    store = ParamStore()
    store.commit(x, 1.0, at=0.0, source_op_id="op")
    store.commit(a, 1.0, at=0.0, source_op_id="op", dependency_versions={x: 1})
    store.commit(y, 1.0, at=0.0, source_op_id="op", dependency_versions={a: 1})
    store.commit(b, 1.0, at=0.0, source_op_id="op", dependency_versions={y: 1})
    store.commit(c, 1.0, at=0.0, source_op_id="op", dependency_versions={a: 1})
    store.commit(d, 1.0, at=0.0, source_op_id="op", dependency_versions={c: 1})
    return store


@pytest.mark.parametrize(
    ("tolerance", "b_valid"), [(None, False), (0.1, True)], ids=["no-tolerance", "within"]
)
def test_tolerance_is_judged_per_key_within_one_commit(tolerance, b_valid):
    x, a, y, b, c, d = (("0", n) for n in "xaybcd")
    store = _graph()
    _, hit = store.commit_many(
        {x: 2.0, y: 1.01}, at=1.0, source_op_id="update", tolerance=tolerance
    )
    for key in (a, c, d):
        assert not store.is_valid(key, 2.0)
    assert store.is_valid(x, 2.0) and store.is_valid(y, 2.0)
    assert store.is_valid(b, 2.0) is b_valid
    assert set(hit) == ({a, c, d} if b_valid else {a, c, d, b})


def test_a_first_value_invalidates_what_was_computed_while_the_key_was_absent():
    store = ParamStore()
    store.commit(RABI, 0.3, at=0.0, source_op_id="r", dependency_versions={FREQ: 0})
    _, hit = store.commit(FREQ, 5.0, at=1.0, source_op_id="f", tolerance=1.0)
    assert hit == (RABI,)
    rabi = store.current(RABI)
    assert rabi is not None and rabi.invalidated_by == "f"
    # Later updates keep their tolerance.
    store.commit(HPI, 0.1, at=2.0, source_op_id="h", dependency_versions={FREQ: 1})
    _, hit = store.commit(FREQ, 5.5, at=3.0, source_op_id="f2", tolerance=1.0)
    assert hit == ()


def test_an_absent_or_accept_anything_first_write_invalidates_nothing():
    store = ParamStore()
    store.commit(RABI, 0.3, at=0.0, source_op_id="r", dependency_versions={FREQ: 0})
    assert store.commit(FREQ, None, at=1.0, source_op_id="gone")[1] == ()
    other = ParamStore()
    other.commit(RABI, 0.3, at=0.0, source_op_id="r", dependency_versions={FREQ: 0})
    assert other.commit(FREQ, 5.0, at=1.0, source_op_id="f", tolerance=math.inf)[1] == ()
