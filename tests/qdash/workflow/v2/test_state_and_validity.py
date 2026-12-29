"""Versioned store commits, invalidation, TTL and snapshot validity."""

from __future__ import annotations

import pytest

from qdash.workflow.v2.model import BARRIER_TASK
from qdash.workflow.v2.state import DependencyTracker, ParamStore, derive_rw_dependencies

from .v2_helpers import op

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


def test_commits_are_versioned_and_keep_history():
    store = ParamStore()
    first, _ = store.commit(FREQ, 5.0, at=0.0, source_op_id="a", ttl_s=10.0)
    second, _ = store.commit(FREQ, 5.1, at=3.0, source_op_id="b")
    assert (first.version, second.version) == (1, 2)
    assert first.valid_until == 10.0
    assert second.valid_until is None
    assert store.version(FREQ) == 2
    assert store.value(FREQ) == 5.1
    assert [r.source_op_id for r in store.history(FREQ)] == ["a", "b"]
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
    assert record.dependency_versions == {FREQ: 1}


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
