"""Memory bounds of the parameter store history and the event log."""

from __future__ import annotations

import math

import numpy as np
import pytest

from qdash.workflow.v2 import Engine, ParamStore
from qdash.workflow.v2.engine import EventLog
from qdash.workflow.v2.model import HardwareProfile

from .fakes import FREQ
from .v2_helpers import line_device, op

KEY = ("0", FREQ)


def commit_versions(store: ParamStore, count: int) -> None:
    for i in range(count):
        store.commit(KEY, float(i), at=float(i), source_op_id=f"w{i}")


def test_a_bounded_store_keeps_the_most_recent_versions():
    store = ParamStore(max_history_per_key=2)
    commit_versions(store, 5)
    assert [r.version for r in store.history(KEY)] == [4, 5]
    assert store.value(KEY) == 4.0
    assert store.record(KEY, 5) is store.current(KEY)
    assert store.record(KEY, 1) is None
    assert store.next_commit_id == 6


def test_a_pinned_version_survives_pruning_until_unpinned():
    store = ParamStore(max_history_per_key=1)
    commit_versions(store, 2)
    store.pin(KEY, 2)
    store.commit(KEY, 9.0, at=9.0, source_op_id="w9")
    store.commit(KEY, 10.0, at=10.0, source_op_id="w10")
    assert [r.version for r in store.history(KEY)] == [2, 4]
    pinned = store.record(KEY, 2)
    assert pinned is not None and pinned.value == 1.0
    store.unpin(KEY, 2)
    assert [r.version for r in store.history(KEY)] == [4]


def test_an_unbounded_store_keeps_every_version():
    store = ParamStore()
    commit_versions(store, 5)
    assert [r.version for r in store.history(KEY)] == [1, 2, 3, 4, 5]
    assert store.record(KEY, 3) is not None


@pytest.mark.parametrize("bad", [0, -1, True])
def test_bounds_must_be_positive(bad):
    with pytest.raises(ValueError, match="max_history_per_key"):
        ParamStore(max_history_per_key=bad)
    with pytest.raises(ValueError, match="max_events"):
        EventLog(max_events=bad)


def test_a_bounded_event_log_keeps_recent_events_and_counts_all():
    log = EventLog(max_events=3)
    for i in range(5):
        log.append(float(i), "admit" if i % 2 else "submit", (f"op{i}",))
    assert len(log) == 3 and log.total == 5
    assert [e.seq for e in log] == [2, 3, 4]
    assert [e.seq for e in log.of_kind("admit")] == [3]
    assert len(log.digest()) == 64


def test_an_engine_bounds_its_event_log():
    engine = Engine(line_device(4, mux_size=1), HardwareProfile("p"), max_events=2)
    engine.submit([op(f"o{i}", [str(i)], writes=[(str(i), "x")]) for i in range(4)])
    assert len(engine.events) == 2 and engine.events.total >= 4


def test_a_held_record_keeps_its_task_id_beyond_the_id_bound():
    store = ParamStore(max_task_ids=1)
    store.commit(("0", "a"), 1.0, at=0.0, source_op_id="w", task_id="held")
    store.commit(("1", "b"), 2.0, at=0.0, source_op_id="w", task_id="newer")
    assert store.has_task_id("held") and store.has_task_id("newer")
    pruned = ParamStore(max_history_per_key=1, max_task_ids=1)
    pruned.commit(("0", "a"), 1.0, at=0.0, source_op_id="w", task_id="old")
    pruned.commit(("0", "a"), 2.0, at=1.0, source_op_id="w", task_id="new")
    assert not pruned.has_task_id("old") and pruned.has_task_id("new")


def test_pruning_array_values_keeps_multi_output_commits_atomic():
    store = ParamStore(max_history_per_key=1)
    for at in (0.0, 1.0, 2.0):
        store.commit_many(
            {("0", "trace"): np.array([at, 1.0]), ("0", "other"): np.array([2.0, at])},
            at=at,
            source_op_id="w",
        )
    assert [r.version for r in store.history(("0", "trace"))] == [3]
    assert [r.version for r in store.history(("0", "other"))] == [3]


@pytest.mark.parametrize("bad", [1.5, math.nan, math.inf, "2", True, 0])
def test_size_bounds_must_be_positive_ints(bad):
    for build in (
        lambda: ParamStore(max_history_per_key=bad),
        lambda: ParamStore(max_task_ids=bad),
        lambda: EventLog(max_events=bad),
    ):
        with pytest.raises(ValueError, match="int of at least 1"):
            build()
