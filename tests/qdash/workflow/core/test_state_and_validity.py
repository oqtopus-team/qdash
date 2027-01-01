"""Versioned store commits, invalidation, TTL and snapshot validity."""

from __future__ import annotations

import pytest

from qdash.workflow.core.dependencies import DependencyTracker, derive_rw_dependencies
from qdash.workflow.core.operation import BARRIER_TASK
from qdash.workflow.core.parameters import ParamStore

from .helpers import op

FREQ = ("0", "qubit_frequency")
RABI = ("0", "rabi_amplitude")
HPI = ("0", "hpi_amplitude")


def chain_store() -> ParamStore:
    store = ParamStore()
    store.commit(FREQ, 5.0, at=0.0, source_op_id="f")
    store.commit(RABI, 0.3, at=1.0, source_op_id="r", dependency_versions={FREQ: 1})
    store.commit(HPI, 0.15, at=2.0, source_op_id="h", dependency_versions={RABI: 1})
    return store


def test_commits_are_versioned_and_keep_the_current_record():
    store = ParamStore()
    first = store.commit(FREQ, 5.0, at=0.0, source_op_id="a", ttl_s=10.0)
    second = store.commit(FREQ, 5.1, at=3.0, source_op_id="b")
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


def test_an_overwrite_invalidates_nothing_computed_from_the_old_value():
    store = chain_store()
    store.commit(FREQ, 9.0, at=5.0, source_op_id="f2")
    for key, versions in ((RABI, {FREQ: 1}), (HPI, {RABI: 1})):
        record = store.current(key)
        assert record is not None and record.is_valid(6.0)
        # The version it was computed from stays on record.
        assert dict(record.dependency_versions) == versions
    assert store.version(FREQ) == 2


def test_recommit_of_a_dependent_clears_only_its_own_dependency():
    store = chain_store()
    store.commit(RABI, 0.31, at=3.0, source_op_id="r2", dependency_versions={})
    # The pulse was computed from the amplitude measured at the old frequency.
    assert store.invalidate(FREQ, by="operator") == (FREQ, HPI)
    assert store.is_valid(RABI, 4.0)


def test_read_modify_write_does_not_depend_on_itself():
    store = ParamStore()
    store.commit(FREQ, 5.0, at=0.0, source_op_id="a")
    record = store.commit(FREQ, 5.3, at=1.0, source_op_id="ramsey", dependency_versions={FREQ: 1})
    assert store.is_valid(FREQ, 2.0)
    assert record.dependency_versions == {}


def test_explicit_invalidation_propagates_once():
    store = chain_store()
    assert store.invalidate(FREQ, by="operator") == (FREQ, HPI, RABI)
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


def test_commit_many_records_the_inputs_it_did_not_replace():
    freq, amp, derived = ("0", "qubit_frequency"), ("0", "control_amplitude"), ("0", "z")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="bring_up")
    store.commit(amp, 0.1, at=0.0, source_op_id="bring_up")
    store.commit(derived, 1.0, at=0.5, source_op_id="p", dependency_versions={freq: 1})
    records = store.commit_many(
        {freq: 5.5, amp: 0.2},
        at=1.0,
        source_op_id="chevron",
        dependency_versions={freq: 1, amp: 1, ("0", "readout"): 3},
    )
    assert records[freq].dependency_versions == {("0", "readout"): 3}
    assert records[amp].dependency_versions == {("0", "readout"): 3}
    assert all(store.is_valid(key, 2.0) for key in (freq, amp, derived))


def test_explicit_invalidation_ends_in_a_dependency_cycle():
    freq, rabi = ("0", "qubit_frequency"), ("0", "rabi_amplitude")
    store = ParamStore()
    store.commit(freq, 5.0, at=0.0, source_op_id="chevron")
    store.commit(rabi, 0.5, at=1.0, source_op_id="rabi", dependency_versions={freq: 1})
    # The frequency is refined from the fit that was measured at the old one.
    store.commit(freq, 5.01, at=2.0, source_op_id="ramsey", dependency_versions={freq: 1, rabi: 1})
    assert store.is_valid(freq, 3.0) and store.is_valid(rabi, 3.0)
    assert store.invalidate(rabi, by="operator") == (rabi, freq)


def test_explicit_invalidation_reaches_every_branch_computed_from_the_value():
    """X -> A -> Y -> B, and A -> C -> D (each arrow: the right depends on the left)."""
    x, a, y, b, c, d = (("0", n) for n in "xaybcd")
    store = ParamStore()
    store.commit(x, 1.0, at=0.0, source_op_id="op")
    for key, source in ((a, x), (y, a), (b, y), (c, a), (d, c)):
        store.commit(key, 1.0, at=0.0, source_op_id="op", dependency_versions={source: 1})
    assert set(store.invalidate(a, by="operator")) == {a, y, b, c, d}
    assert store.is_valid(x, 1.0)
    for key in (a, y, b, c, d):
        record = store.current(key)
        assert record is not None and record.invalidated_by == "operator"
