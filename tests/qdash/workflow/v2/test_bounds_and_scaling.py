"""Memory bounds (store history, event log) and per-batch cost at 1024 qubits."""

from __future__ import annotations

import copy
import math
import time
from typing import Any

import numpy as np
import pytest

from qdash.workflow.v2 import Engine, ParamStore, Runner, TaskCall, plan_from_calls
from qdash.workflow.v2.engine import EventLog
from qdash.workflow.v2.model import Device, HardwareProfile

from .test_runner import FREQ, REGISTRY, FakeBackend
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


def chip(n: int) -> tuple[list[str], ParamStore]:
    qids = [str(i) for i in range(n)]
    store = ParamStore(max_history_per_key=2)
    for qid in qids:
        store.commit((qid, FREQ), 5.0, at=-1.0, source_op_id="seed")
    return qids, store


def test_a_1024_qubit_run_stays_linear_per_batch_and_bounded(monkeypatch: pytest.MonkeyPatch):
    qids, store = chip(1024)
    calls = [TaskCall("CheckFreq"), TaskCall("CheckFreq", call_id="again", run={"detuning": 0.1})]
    plan = plan_from_calls(qids, calls, REGISTRY)
    # Every op claims the whole (unmapped) chip, so it runs alone: 2048 batches.
    runner = Runner(Device("unmapped", {}, {}, {}), FakeBackend(), REGISTRY, store=store)
    runner.max_events = 500
    scans = 0
    ops = Engine.ops

    def counting_ops(self: Engine) -> Any:
        nonlocal scans
        scans += 1
        return ops(self)

    copies = 0
    deepcopy = copy.deepcopy

    def counting_deepcopy(value: Any, memo: Any = None) -> Any:
        nonlocal copies
        copies += 1
        return deepcopy(value, memo)

    monkeypatch.setattr(Engine, "ops", counting_ops)
    monkeypatch.setattr("qdash.workflow.v2.runner.copy.deepcopy", counting_deepcopy)
    started = time.perf_counter()
    summary = runner.run(plan)
    elapsed = time.perf_counter() - started
    assert summary.status_counts == {"committed": 2048}
    assert summary.batches_executed == 2048
    # The summary reads the op list once; reporting never rescans the plan per batch.
    assert scans == 1
    # A bounded number of copies per op, not one copy of every recorded result per batch.
    assert copies <= 8 * 2048
    assert all(len(store.history((q, FREQ))) <= 2 for q in qids)
    engine = runner.engine
    assert engine is not None
    assert len(engine.events) == 500 < engine.events.total
    assert len(runner.task_results) == 2048
    assert elapsed < 60, f"2048 ops on 1024 qubits took {elapsed:.1f}s"


def test_snapshot_cost_does_not_grow_with_recorded_results(monkeypatch: pytest.MonkeyPatch):
    def copies_per_run(n: int) -> int:
        qids, store = chip(n)
        runner = Runner(Device("unmapped", {}, {}, {}), FakeBackend(), REGISTRY, store=store)
        runner.run(plan_from_calls(qids, [TaskCall("CheckFreq")], REGISTRY))
        counted = 0
        deepcopy = copy.deepcopy

        def counting(value: Any, memo: Any = None) -> Any:
            nonlocal counted
            counted += 1
            return deepcopy(value, memo)

        monkeypatch.setattr("qdash.workflow.v2.runner.copy.deepcopy", counting)
        try:
            runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq", call_id="more")], REGISTRY))
        finally:
            monkeypatch.undo()
        return counted

    # One more batch costs the same however many results the runner already holds.
    assert copies_per_run(16) == copies_per_run(256)


class Recorded:
    """An external task history that answers for every task ID it is asked about."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def get_task_result_parameters(self, task_id: str) -> Any:
        self.asked.append(task_id)
        return {"input_parameters": {}, "run_parameters": {"from": {"value": "history"}}}


def test_a_long_session_keeps_bounded_task_results_and_ids():
    qids, _ = chip(6)
    store = ParamStore(max_history_per_key=2, max_task_ids=4)
    for qid in qids:
        store.commit((qid, FREQ), 5.0, at=-1.0, source_op_id="seed")
    history = Recorded()
    runner = Runner(
        Device("unmapped", {}, {}, {}),
        FakeBackend(),
        REGISTRY,
        store=store,
        task_result_provider=history,
        max_cached_task_results=3,
        max_task_ids=4,
    )
    runner.run(plan_from_calls(qids, [TaskCall("CheckFreq")], REGISTRY))
    assert len(runner.task_results) == 3
    assert len(runner._used_task_ids) == 4 and len(store._task_ids) == 4
    first = store.current(("0", FREQ))
    assert first is not None
    evicted = first.task_id or f"{first.source_op_id}#{first.commit_id}"
    assert evicted not in runner.task_results
    assert runner.task_result(evicted) == history.get_task_result_parameters(evicted)
    assert history.asked[0] == evicted


def test_a_held_record_keeps_its_task_id_beyond_the_id_bound():
    store = ParamStore(max_task_ids=1)
    store.commit(("0", "a"), 1.0, at=0.0, source_op_id="w", task_id="held")
    store.commit(("1", "b"), 2.0, at=0.0, source_op_id="w", task_id="newer")
    assert store.has_task_id("held") and store.has_task_id("newer")
    pruned = ParamStore(max_history_per_key=1, max_task_ids=1)
    pruned.commit(("0", "a"), 1.0, at=0.0, source_op_id="w", task_id="old")
    pruned.commit(("0", "a"), 2.0, at=1.0, source_op_id="w", task_id="new")
    assert not pruned.has_task_id("old") and pruned.has_task_id("new")


def test_a_runner_never_reuses_an_id_it_still_holds():
    qids, _ = chip(2)
    ids = iter(["a", "b", "a"])
    runner = Runner(
        Device("unmapped", {}, {}, {}),
        FakeBackend(),
        REGISTRY,
        store=ParamStore(max_task_ids=1),
        task_id_factory=lambda: next(ids),
        max_task_ids=1,
    )
    for qid in qids:
        runner.store.commit((qid, FREQ), 5.0, at=-1.0, source_op_id="seed")
    first = runner.run(plan_from_calls(qids, [TaskCall("CheckFreq")], REGISTRY))
    assert first.status_counts == {"committed": 2}
    again = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq", call_id="x")], REGISTRY))
    assert again.status_counts == {"failed": 1}
    assert "already names" in next(iter(again.errors.values()))


@pytest.mark.parametrize(
    "bounds", [{"max_cached_task_results": 0}, {"max_task_ids": -1}, {"max_task_ids": True}]
)
def test_runner_bounds_are_checked_up_front(bounds):
    with pytest.raises(ValueError, match="at least 1"):
        Runner(Device("unmapped", {}, {}, {}), FakeBackend(), REGISTRY, **bounds)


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
        lambda: Runner(Device("u", {}, {}, {}), FakeBackend(), REGISTRY, max_events=bad),
        lambda: Runner(
            Device("u", {}, {}, {}), FakeBackend(), REGISTRY, max_cached_task_results=bad
        ),
        lambda: Runner(Device("u", {}, {}, {}), FakeBackend(), REGISTRY, max_task_ids=bad),
    ):
        with pytest.raises(ValueError, match="int of at least 1"):
            build()
