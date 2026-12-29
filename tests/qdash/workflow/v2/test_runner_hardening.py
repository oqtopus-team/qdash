"""Hardening of the runner and the store: the final input check after ``on_batch_start``
(B1), failure-atomic validated commits (B2), unique commit provenance (B3), blocked
barriers (B4), per-target fused provenance (I1), isolated provenance and results (I2, I6),
error reports on exceptional exits (I3), and unreadable provenance (I4)."""

from __future__ import annotations

import math
import threading
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    FigureArtifact,
    PostProcessResult,
    RunParameterModel,
    RunParameterSpec,
    RunResult,
)
from qdash.workflow.v2 import PlanBuilder, Runner, RunObserver, TaskCall, TaskRun, plan_from_calls
from qdash.workflow.v2 import runner as runner_module
from qdash.workflow.v2.adapter import task_spec_from_base_task
from qdash.workflow.v2.runner import _SnapshotProvider, task_id_of
from qdash.workflow.v2.state import ParamStore

from .test_runner import (
    FREQ,
    REGISTRY,
    AmplitudeRunner,
    CheckAmplitude,
    CheckFreq,
    FakeBackend,
    Recorder,
    make_runner,
    seeded_store,
)
from .test_runner_edges import Interrupted, TimedBackend
from .test_runner_safety import lo_device

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.v2.model import Batch, ParamKey


class SlowObserver(RunObserver):
    """Takes 10 s to note a batch start, on the backend's clock."""

    def __init__(self, backend: TimedBackend) -> None:
        self.backend = backend

    @override
    def on_batch_start(self, batch: Batch, now: float) -> None:
        self.backend.time += 10.0


def test_b1_a_slow_batch_start_observer_cannot_let_an_expired_input_through():
    backend = TimedBackend()
    store = ParamStore()
    store.commit(("0", FREQ), 5.0, at=0.0, source_op_id="seed", ttl_s=5.0)
    runner = Runner(
        lo_device(),
        backend,
        REGISTRY,
        store=store,
        observers=[SlowObserver(backend)],
        clock=lambda: backend.time,
    )
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY), now=0.0)
    assert backend.events == []
    assert summary.batches_executed == 0
    assert summary.status_counts == {"ready": 1}


class Publisher(RunObserver):
    """Publishes a newer value of the input while the batch starts, every time."""

    def __init__(self, store: ParamStore) -> None:
        self.store = store

    @override
    def on_batch_start(self, batch: Batch, now: float) -> None:
        self.store.commit(("0", FREQ), 6.0 + now, at=now, source_op_id="publisher")


def test_b1_a_value_replaced_by_a_batch_start_observer_is_never_measured():
    store = seeded_store(q0=5.0)
    backend = FakeBackend()
    runner = Runner(lo_device(), backend, REGISTRY, store=store, observers=[Publisher(store)])
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert backend.events == []
    assert summary.failed_ops == ("step:CheckFreq@0",)
    assert "inputs kept changing" in summary.errors["step:CheckFreq@0"]


def seeded_chain() -> ParamStore:
    store = ParamStore()
    store.commit(("0", "x"), 5.0, at=0.0, source_op_id="w")
    store.commit(("0", "z"), 1.0, at=0.0, source_op_id="p", dependency_versions={("0", "x"): 1})
    return store


@pytest.mark.parametrize(
    "bad",
    [
        10**400,
        math.nan,
        math.inf,
        True,
        np.bool_(True),
        Decimal("NaN"),
        3 + 4j,
        np.complex64(1 + 1j),
        np.float32("nan"),
        "inf",
        {"trace": [1.0, math.nan]},
        np.array([1.0, np.inf]),
        np.array([True]),
    ],
    ids=[
        "huge-int",
        "nan",
        "inf",
        "bool",
        "np-bool",
        "decimal-nan",
        "complex",
        "np-complex",
        "np-nan",
        "inf-string",
        "nested-nan",
        "array-inf",
        "bool-array",
    ],
)
def test_b2_invalid_values_leave_the_store_untouched(bad):
    store = seeded_chain()
    before = {key: store.history(key) for key in store.values()}
    with pytest.raises(ValueError, match="value of"):
        store.commit_many(
            {("0", "a"): 1.0, ("0", "x"): bad},
            at=1.0,
            source_op_id="op",
            tolerance=0.1,
        )
    assert {key: store.history(key) for key in store.values()} == before
    assert store.is_valid(("0", "z"), 2.0)
    assert store.current(("0", "a")) is None
    record, _ = store.commit(("0", "a"), 1.0, at=1.0, source_op_id="next")
    assert record.commit_id == 3


def test_b2_finite_and_structured_values_are_accepted():
    store = ParamStore()
    for value in (
        np.float32(1.5),
        Decimal("2.5"),
        "a label",
        {"trace": [1.0, 2.0], "unit": "GHz"},
        np.array([1.0, 2.0]),
    ):
        store.commit(("0", "v"), value, at=0.0, source_op_id="op")
    assert store.version(("0", "v")) == 5


def test_b3_every_commit_gets_its_own_id_even_at_the_same_time():
    store = ParamStore()
    records, _ = store.commit_many({("0", "a"): 1.0, ("0", "b"): 2.0}, at=0.0, source_op_id="op")
    again, _ = store.commit_many({("0", "a"): 1.0, ("0", "b"): 2.0}, at=0.0, source_op_id="op")
    assert records[("0", "a")].commit_id == records[("0", "b")].commit_id == 1
    assert again[("0", "a")].commit_id == again[("0", "b")].commit_id == 2
    assert task_id_of(records[("0", "a")]) != task_id_of(again[("0", "a")])


def test_b3_reruns_at_the_same_clock_time_keep_separate_provenance():
    runner = Runner(
        lo_device(), FakeBackend(), REGISTRY, store=seeded_store(q0=5.0), clock=lambda: 0.0
    )
    plan = plan_from_calls(["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})], REGISTRY)
    runner.run(plan)
    first = task_id_of(runner.store.history(("0", FREQ))[1])
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq", run={"detuning": 2.0})], REGISTRY))
    second = task_id_of(runner.store.history(("0", FREQ))[2])
    results = runner.task_results
    assert first != second
    assert {first, second} <= set(results)
    assert results[first]["run_parameters"]["detuning"]["value"] == 1.0
    assert results[second]["run_parameters"]["detuning"]["value"] == 2.0


@pytest.mark.parametrize("observed", [True, False])
def test_b4_a_blocked_barrier_is_reported_without_crashing(observed):
    recorder = Recorder()
    names = ("Rejecting", "CheckFreq")
    plan = (
        PlanBuilder()
        .add_1q("a", ["0"], [TaskCall("Rejecting")])
        .barrier()
        .add_1q("b", ["1"], [TaskCall("CheckFreq")])
        .build({name: task_spec_from_base_task(REGISTRY[name]) for name in names})
    )
    runner = make_runner(
        FakeBackend(), store=seeded_store(q0=5.0, q1=5.0), observers=[recorder] if observed else []
    )
    summary = runner.run(plan)
    assert set(summary.failed_ops) == {"a:Rejecting@0", "barrier:1", "b:CheckFreq@1"}
    assert "blocked" in summary.errors["barrier:1"]
    if observed:
        reported = [c[1] for c in recorder.calls if c[0] == "error"]
        assert sorted(reported) == ["a:Rejecting@0", "b:CheckFreq@1", "barrier:1"]


class ShotsRunner(AmplitudeRunner):
    """Reports changed shots for qubit 1 only."""

    @override
    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        if qid == "1":
            return {"shots": RunParameterModel(value=99, value_type="int")}
        return None


class PerTargetShots(CheckAmplitude):
    """Resolves shots per target, so a shared task ends with the last target's value."""

    name = "PerTargetShots"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(value_type="int", default=1)
    }

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = ShotsRunner()

    @override
    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        self.run_parameters["shots"].value = 10 + int(qid)


def test_i1_fused_provenance_is_recorded_per_target():
    registry = {**REGISTRY, "PerTargetShots": PerTargetShots}
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0, q1=6.0))
    runner.task_registry = registry
    runner.run(plan_from_calls(["0", "1", "2"], [TaskCall("PerTargetShots")], registry))
    engine = runner.engine
    assert engine is not None
    assert any(len(e.op_ids) == 3 for e in engine.events.of_kind("admit"))
    results = runner.task_results

    def recorded(qid: str) -> Any:
        record = runner.store.current((qid, "amplitude"))
        assert record is not None
        return results[task_id_of(record)]

    assert recorded("0")["run_parameters"]["shots"]["value"] == 10
    assert recorded("1")["run_parameters"]["shots"]["value"] == 99
    assert recorded("2")["run_parameters"]["shots"]["value"] == 12
    assert recorded("0")["input_parameters"][FREQ]["value"] == 5.0
    assert recorded("1")["input_parameters"][FREQ]["value"] == 6.0


def test_i2_provenance_cannot_be_changed_through_copies():
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0))
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})], REGISTRY))
    (task_id,) = runner.task_results
    runner.task_results[task_id]["run_parameters"]["detuning"]["value"] = -1.0
    assert runner.task_results[task_id]["run_parameters"]["detuning"]["value"] == 1.0
    provider = _SnapshotProvider({}, runner.task_results)
    served = provider.get_task_result_parameters(task_id)
    assert served is not None
    served["run_parameters"]["detuning"]["value"] = -2.0
    again = provider.get_task_result_parameters(task_id)
    assert again is not None
    assert again["run_parameters"]["detuning"]["value"] == 1.0


def test_i3_blocked_ops_are_reported_when_the_run_is_interrupted():
    recorder = Recorder()
    registry = {**REGISTRY, "Interrupted": Interrupted}
    runner = Runner(
        lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0), observers=[recorder]
    )
    calls = [TaskCall("Interrupted"), TaskCall("CheckFreq")]
    with pytest.raises(KeyboardInterrupt):
        runner.run(plan_from_calls(["0"], calls, registry))
    errors = [(c[1], c[2]) for c in recorder.calls if c[0] == "error"]
    assert errors == [("step:Interrupted@0", True), ("step:CheckFreq@0", False)]
    assert "lo" in runner.quarantined


class UnreadableRunner(AmplitudeRunner):
    @override
    def post_run_parameters(self, qid: str) -> Mapping[str, RunParameterModel] | None:
        if qid == "1":
            raise RuntimeError("readback failed")
        return None


class Unreadable(CheckAmplitude):
    name = "Unreadable"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = UnreadableRunner()


def test_i4_unreadable_provenance_fails_only_its_target():
    registry = {**REGISTRY, "Unreadable": Unreadable}
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0, q1=6.0))
    runner.task_registry = registry
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("Unreadable")], registry))
    assert summary.status_counts == {"committed": 1, "failed": 1}
    assert "provenance unavailable" in summary.errors["step:Unreadable@1"]
    assert summary.final_values[("0", "amplitude")] == 0.5
    assert ("1", "amplitude") not in summary.final_values


class Vandal(RunObserver):
    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        result.output_parameters[FREQ].value = -1.0
        result.figures.append("vandalized")


class Witness(RunObserver):
    def __init__(self) -> None:
        self.seen: list[tuple[Any, list[Any]]] = []

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.seen.append((result.output_parameters[FREQ].value, list(result.figures)))


def test_i6_each_observer_gets_its_own_result():
    witness = Witness()
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0), observers=[Vandal(), witness])
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert witness.seen == [(5.0, [])]
    assert summary.final_values[("0", FREQ)] == 5.0


def test_the_base_observer_is_a_no_op():
    summary = make_runner(FakeBackend(), store=seeded_store(q0=5.0), observers=[RunObserver()]).run(
        plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY)
    )
    assert summary.status_counts == {"committed": 1}


class LockedFigure:
    """Stands in for a Matplotlib figure: it holds a lock, so it cannot be deep-copied."""

    def __init__(self) -> None:
        self.lock = threading.RLock()


ARTIFACT = FigureArtifact.from_plotly_json({"data": [], "layout": {}})
LOCKED = LockedFigure()


class WithFigures(CheckFreq):
    name = "WithFigures"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = self.accept(outputs={FREQ: run_result.raw_result}, figures=[ARTIFACT])
        result.figures.append(LOCKED)
        return result


class FigureCollector(RunObserver):
    def __init__(self) -> None:
        self.figures: list[list[Any]] = []

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.figures.append(list(result.figures))
        result.figures.clear()


def test_i6_uncopyable_figures_reach_every_observer_without_stopping_the_run():
    registry = {**REGISTRY, "WithFigures": WithFigures}
    first, second = FigureCollector(), FigureCollector()
    runner = Runner(
        lo_device(),
        FakeBackend(),
        registry,
        store=seeded_store(q0=5.0, q1=5.0),
        observers=[first, second],
    )
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("WithFigures")], registry))
    assert summary.status_counts == {"committed": 2}
    assert summary.observer_errors == ()
    for collector in (first, second):
        assert len(collector.figures) == 2
        for figures in collector.figures:
            assert figures[0] is ARTIFACT
            assert figures[1] is LOCKED


def test_i6_a_failed_copy_stays_inside_that_observer(monkeypatch):
    def broken_copy(result: PostProcessResult) -> PostProcessResult:
        raise TypeError("cannot pickle 'mappingproxy' object")

    monkeypatch.setattr(runner_module, "_copy_result", broken_copy)
    recorder = Recorder()
    runner = make_runner(
        FakeBackend(), store=seeded_store(q0=5.0, q1=5.0), observers=[FigureCollector(), recorder]
    )
    summary = runner.run(plan_from_calls(["0", "1"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.status_counts == {"committed": 2}
    assert len(summary.observer_errors) == 4
    assert all("mappingproxy" in error for error in summary.observer_errors)
    assert [c[0] for c in recorder.calls].count("batch") == 2


class PointsRunner(AmplitudeRunner):
    pass


class PerTargetPoints(CheckAmplitude):
    """Rewrites one list in place for each target, as a sweep helper might."""

    name = "PerTargetPoints"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "points": RunParameterSpec(value_type="list", default=[0])
    }

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._runner = PointsRunner()

    @override
    def resolve_run_parameters(self, backend: BaseBackend, qid: str) -> None:
        points = self.run_parameters["points"].value
        assert isinstance(points, list)
        points.clear()
        points.extend([int(qid), int(qid) * 10])


def test_i1_list_run_parameters_keep_each_targets_own_value():
    registry = {**REGISTRY, "PerTargetPoints": PerTargetPoints}
    runner = make_runner(FakeBackend(), store=seeded_store(q0=5.0, q1=5.0, q2=5.0))
    runner.task_registry = registry
    runner.run(plan_from_calls(["0", "1", "2"], [TaskCall("PerTargetPoints")], registry))
    engine = runner.engine
    assert engine is not None
    assert any(len(e.op_ids) == 3 for e in engine.events.of_kind("admit"))
    results = runner.task_results
    for qid in ("0", "1", "2"):
        record = runner.store.current((qid, "amplitude"))
        assert record is not None
        points = results[task_id_of(record)]["run_parameters"]["points"]["value"]
        assert list(points) == [int(qid), int(qid) * 10]


class WithRawData(CheckFreq):
    name = "WithRawData"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        result = self.accept(outputs={FREQ: run_result.raw_result})
        result.raw_data.append({"samples": [1.0, 2.0], "handle": LOCKED})
        return result


class SampleEditor(RunObserver):
    def __init__(self) -> None:
        self.seen: list[list[float]] = []
        self.handles: list[object] = []

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        (item,) = result.raw_data
        self.seen.append(list(item["samples"]))
        self.handles.append(item["handle"])
        item["samples"][0] = 999.0


def test_i6_copyable_values_next_to_an_uncopyable_handle_are_still_isolated():
    registry = {**REGISTRY, "WithRawData": WithRawData}
    first, second = SampleEditor(), SampleEditor()
    runner = Runner(
        lo_device(), FakeBackend(), registry, store=seeded_store(q0=5.0), observers=[first, second]
    )
    summary = runner.run(plan_from_calls(["0"], [TaskCall("WithRawData")], registry))
    assert summary.status_counts == {"committed": 1}
    assert summary.observer_errors == ()
    assert first.seen == second.seen == [[1.0, 2.0]]
    assert first.handles == second.handles == [LOCKED]


def test_i6_isolation_keeps_cycles_and_shared_references():
    shared = [1.0]
    cyclic: dict[str, Any] = {"a": shared, "b": shared, "lock": LOCKED}
    cyclic["self"] = cyclic
    copied = runner_module._isolated(cyclic)
    assert isinstance(copied, dict)
    assert copied is not cyclic
    assert copied["self"] is copied
    assert copied["a"] is copied["b"] and copied["a"] is not shared
    assert copied["lock"] is LOCKED
    assert runner_module._isolated((shared, {shared[0]})) == ([1.0], {1.0})


class Handle:
    """An external handle that cannot be deep-copied (it holds a lock)."""

    def __init__(self, title: str, items: list[Any] | None = None) -> None:
        self.title = title
        self.items = items
        self.lock = threading.RLock()


def test_i6_repeated_references_to_an_uncopyable_handle_share_the_intact_original():
    handle = Handle("original")
    copied = runner_module._isolated({"first": handle, "again": handle})
    assert isinstance(copied, dict)
    assert copied["first"] is handle
    assert copied["again"] is handle
    assert copied["again"].title == "original"
    assert vars(copied["again"]) == vars(handle)


def test_i6_a_failed_handle_copy_does_not_truncate_a_list_it_shares():
    # Copying the handle copies its list up to the uncopyable third element and then fails:
    # that truncated half-copy must not be what the separate reference to the list gets.
    inner = Handle("inner")
    the_list: list[Any] = [1.0, 2.0, inner]
    handle = Handle("with list", the_list)
    copied = runner_module._isolated({"handle": handle, "shared": the_list})
    assert isinstance(copied, dict)
    assert copied["handle"] is handle
    assert copied["shared"] == [1.0, 2.0, inner]
    assert copied["shared"][2] is inner
    assert copied["shared"] is not the_list
    copied["shared"][0] = 999.0
    assert the_list == [1.0, 2.0, inner]
