"""Memory bounds: the parameter store keeps one record per key, the event log a window."""

from __future__ import annotations

import math

import numpy as np
import pytest

from qdash.workflow.core import ParamStore, Scheduler
from qdash.workflow.core.operation import HardwareProfile
from qdash.workflow.core.scheduler import EventLog

from .fakes import FREQ
from .helpers import line_device, op

KEY = ("0", FREQ)


def test_the_store_keeps_only_the_current_record_of_a_key():
    store = ParamStore()
    for i in range(5):
        store.commit(KEY, float(i), at=float(i), source_op_id=f"w{i}", revision=10 + i)
    record = store.current(KEY)
    assert record is not None
    assert (record.version, record.value, record.revision) == (5, 4.0, 14)
    assert store.keys() == (KEY,)


def test_multi_output_array_commits_replace_every_output_together():
    store = ParamStore()
    for at in (0.0, 1.0, 2.0):
        store.commit_many(
            {("0", "trace"): np.array([at, 1.0]), ("0", "other"): np.array([2.0, at])},
            at=at,
            source_op_id="w",
        )
    assert store.version(("0", "trace")) == store.version(("0", "other")) == 3
    assert np.array_equal(store.value(("0", "trace")), [2.0, 1.0])


@pytest.mark.parametrize("bad", [0, -1, True])
def test_bounds_must_be_positive(bad):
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
    engine = Scheduler(line_device(4, mux_size=1), HardwareProfile("p"), max_events=2)
    engine.submit([op(f"o{i}", [str(i)], writes=[(str(i), "x")]) for i in range(4)])
    assert len(engine.events) == 2 and engine.events.total >= 4


@pytest.mark.parametrize("bad", [1.5, math.nan, math.inf, "2", True, 0])
def test_size_bounds_must_be_positive_ints(bad):
    with pytest.raises(ValueError, match="int of at least 1"):
        EventLog(max_events=bad)
