"""Batches run on a driver thread stay within what their task and backend can measure, and
report how they ended as they did.

- A plan lowered without a backend still runs within the bounds of the backend measuring
  it, kind by kind; a runner declared for another kind of target never fuses, and a fused
  batch its task or backend cannot run is refused before it measures.
- A batch refused before measuring reports ``not_run`` (an input would expire) or
  ``cancelled`` (the run stopped), never ``failed``.
- Re-suspecting a write already remembered keeps every other remembered write.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import BaseBackend, BatchCapability, RunResult
from qdash.workflow.core import BatchPolicy, HardwareProfile, PlanBuilder, TaskCall
from qdash.workflow.execution import session as session_module
from qdash.workflow.execution.prefect_observer import BatchObserver, BatchTelemetry
from qdash.workflow.execution.session import MAX_UNVERIFIED_TASKS_PER_KEY
from qdash.workflow.planning import task_spec_from_base_task

from ..core.fakes import FREQ, CheckFreq, FakeModes, MisdeclaredAmplitude, TunedAmplitude
from .test_session import (
    TASKS,
    Checks,
    Clock,
    Recording,
    WorkerReads,
    calibration,
    disjoint_device,
    eventually,
    execution,
    fused,
    plan_of,
    runs,
    session,
    stored,
    with_capabilities,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

QIDS = pytest.mark.parametrize("qids", [["0"], ["0", "1"]], ids=["single", "fused"])


def batch_calls(backend: Any, task: str = "CheckAmplitude") -> list[tuple[str, ...]]:
    """The targets of each call ``task``'s batch runner made."""
    return [event[2] for event in backend.events if event[:2] == ("batch", task)]


@pytest.mark.parametrize(
    ("one", "two", "fused_calls"),
    [(1, 8, []), (8, 1, [("0", "1")])],
    ids=["qubits-alone", "qubits-fused"],
)
def test_a_plan_lowered_without_a_backend_keeps_the_running_backend_s_kind_bound(
    tmp_path: Path, one: int, two: int, fused_calls: list[tuple[str, ...]]
) -> None:
    backend = with_capabilities(BatchCapability(max_one_qubit_batch=one, max_two_qubit_batch=two))
    running, _ = session(
        calibration(q0=5.0, q1=6.0),
        tmp_path,
        backend=backend,
        device=disjoint_device(),
        policy=BatchPolicy(),
        max_workers=2,
    )
    plan = plan_of(("amp", ["0", "1"], [TaskCall("CheckAmplitude")]))
    # Lowered without a backend, the task's runner alone bounds each op.
    assert {op.max_batch_size for op in plan.ops} == {64}

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 2}
    assert summary.batches_executed == 2 - len(fused_calls)
    assert batch_calls(backend) == fused_calls


def test_a_runner_declared_for_couplings_never_fuses_qubits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TASKS, "MisdeclaredAmplitude", MisdeclaredAmplitude)
    backend = Recording()
    running, _ = fused(calibration(q0=5.0, q1=6.0), tmp_path, backend=backend)
    plan = plan_of(("amp", ["0", "1"], [TaskCall("MisdeclaredAmplitude")]))
    assert {op.max_batch_size for op in plan.ops} == {1}

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 2
    assert batch_calls(backend) == []


def misdeclared_plan(max_batch_size: int) -> Any:
    """Two qubits of MisdeclaredAmplitude, planned as one call by a plan built around the
    adapter (as a hand-made or stale plan may be)."""
    mode = FakeModes().task_mode("MisdeclaredAmplitude") or "qubit"
    spec = replace(
        task_spec_from_base_task(MisdeclaredAmplitude, mode=mode), max_batch_size=max_batch_size
    )
    builder = PlanBuilder("v2").add_1q("amp", ["0", "1"], [TaskCall("MisdeclaredAmplitude")])
    return builder.build({"MisdeclaredAmplitude": spec})


def test_a_fused_batch_its_task_cannot_run_is_refused_before_measuring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TASKS, "MisdeclaredAmplitude", MisdeclaredAmplitude)
    backend = Recording()
    store = calibration(q0=5.0, q1=6.0)
    # A plan built around the adapter fuses them: only the last check refuses.
    running, _ = fused(store, tmp_path, backend=backend)

    summary = running.run(misdeclared_plan(max_batch_size=8), execution_record=execution())

    assert summary.status_counts == {"failed": 2} and summary.batches_executed == 0
    why = "batches two_qubit targets, not one_qubit ones"
    assert all(why in error for error in summary.errors.values()), summary.errors
    assert runs(backend) == [] and batch_calls(backend, "MisdeclaredAmplitude") == []
    assert all("amplitude" not in stored(store, q) for q in ("0", "1"))


class Uncapped(Recording):
    """The recording fake, declaring no ``BatchCapability``: one target per call."""

    capabilities: ClassVar[tuple[Any, ...]] = (FakeModes(),)


@pytest.mark.parametrize(
    "backend",
    [Uncapped(), with_capabilities(BatchCapability(max_one_qubit_batch=1))],
    ids=["no-capability", "capability-of-one"],
)
def test_an_explicit_profile_never_fuses_beyond_what_the_backend_measures(
    tmp_path: Path, backend: Recording
) -> None:
    store = calibration(q0=5.0, q1=6.0)
    # The profile allows 8 per call, the step asks to batch: the backend still decides.
    running, _ = fused(store, tmp_path, backend=backend)
    plan = plan_of(("amp", ["0", "1"], [TaskCall("CheckAmplitude")]))

    summary = running.run(plan, execution_record=execution())

    assert running.profile.max_batch_size == 1
    assert summary.status_counts == {"succeeded": 2}, summary.errors
    assert summary.batches_executed == 2
    assert batch_calls(backend) == []
    assert sorted(call for _, call in runs_of(backend)) == ["0", "1"]


def runs_of(backend: Recording) -> list[tuple[str, str]]:
    """``(task, target)`` of every single-target run of ``backend``."""
    return [(event[1], event[2]) for event in backend.events if event[0] == "run"]


def test_a_batch_step_on_a_backend_without_a_capability_runs_its_targets_one_at_a_time(
    tmp_path: Path,
) -> None:
    from qdash.datamodel.calibration_spec import CalibrationSpec
    from qdash.workflow.planning import CalibrationSegment, lower_calibration_spec

    backend = Uncapped()
    store = calibration(q0=5.0, q1=6.0)
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": {"qids": ["0", "1"]},
            "steps": [
                {
                    "type": "OneQubit",
                    "step_id": "amp",
                    "batch": True,
                    "tasks": [{"name": "CheckAmplitude"}],
                }
            ],
        }
    )
    [segment] = [
        s
        for s in lower_calibration_spec(
            spec, step_targets={"amp": ["0", "1"]}, task_registry=TASKS, backend=backend
        )
        if isinstance(s, CalibrationSegment)
    ]
    # Lowered for this backend, the plan already holds every call to one target.
    assert {op.max_batch_size for op in segment.plan.ops} == {1}
    running, _ = fused(store, tmp_path, backend=backend)

    summary = running.run(segment.plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 2}, summary.errors
    assert summary.batches_executed == 2 and batch_calls(backend) == []


@pytest.mark.parametrize(
    ("capability", "sites", "why"),
    [
        (None, ["0", "1"], "the backend declares no BatchCapability"),
        (
            BatchCapability(max_one_qubit_batch=1, max_two_qubit_batch=8),
            ["0", "1"],
            "the backend measures at most 1 one_qubit targets per call, not 2",
        ),
        (None, ["0"], ""),
        (BatchCapability(max_one_qubit_batch=4), ["0", "1"], ""),
    ],
    ids=["no-capability", "capability-bound", "single-target", "within-bound"],
)
def test_the_last_check_refuses_more_targets_than_the_backend_measures(
    capability: BatchCapability | None, sites: list[str], why: str
) -> None:
    from qdash.workflow.execution.batch_runner import batch_refusal

    refusal = batch_refusal(TASKS["CheckAmplitude"](), sites, capability, planned_disjoint=True)

    assert (why in refusal) if why else refusal == ""


@pytest.mark.parametrize(
    ("run", "why"),
    [
        ({"max_targets": 1}, "TunedAmplitude batches at most 1 targets, not 2"),
        ({"disjoint": 1}, "needs disjoint resources, which the plan did not keep"),
    ],
    ids=["fewer-targets", "disjoint-resources"],
)
def test_a_batch_its_runner_bounds_tighter_for_its_run_is_refused_before_measuring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: dict[str, int], why: str
) -> None:
    # Planned with the runner's defaults (4 qubits, shared resources), run with its own.
    monkeypatch.setitem(TASKS, "TunedAmplitude", TunedAmplitude)
    backend = Recording()
    store = calibration(q0=5.0, q1=6.0)
    running, _ = fused(store, tmp_path, backend=backend)
    plan = plan_of(("amp", ["0", "1"], [TaskCall("TunedAmplitude", run=run)]))
    assert {(op.max_batch_size, op.disjoint_resources) for op in plan.ops} == {(4, False)}

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"failed": 2} and summary.batches_executed == 0
    assert all(why in error for error in summary.errors.values()), summary.errors
    assert runs(backend) == [] and batch_calls(backend) == []


def test_a_batch_within_its_runner_s_bounds_for_its_run_measures_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TASKS, "TunedAmplitude", TunedAmplitude)
    backend = Recording()
    running, _ = fused(calibration(q0=5.0, q1=6.0), tmp_path, backend=backend)
    plan = plan_of(("amp", ["0", "1"], [TaskCall("TunedAmplitude", run={"max_targets": 2})]))

    summary = running.run(plan, execution_record=execution())

    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 1
    assert batch_calls(backend) == [("0", "1")]


@pytest.mark.parametrize("workers", [1, 2])
def test_a_runner_whose_bounds_cannot_be_read_fails_its_batch_before_measuring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    monkeypatch.setitem(TASKS, "TunedAmplitude", TunedAmplitude)
    backend = Recording()
    running, _ = session(
        calibration(q0=5.0, q1=6.0),
        tmp_path,
        backend=backend,
        device=disjoint_device(),
        max_workers=workers,
        session_reuse="safe",
        profile=HardwareProfile("fake", max_batch_size=8),
        policy=BatchPolicy(),
    )

    # max_targets=0 makes the runner's BatchSpec raise: nothing measured, nothing quarantined.
    broken = plan_of(("amp", ["0", "1"], [TaskCall("TunedAmplitude", run={"max_targets": 0})]))
    failed = running.run(broken, execution_record=execution())

    assert failed.status_counts == {"failed": 2} and failed.batches_executed == 0
    assert failed.quarantined_resources == () and not running.quarantined
    assert all("max_targets" in error for error in failed.errors.values()), failed.errors
    assert runs(backend) == [] and batch_calls(backend) == []

    # The same session runs the corrected call at once.
    fixed = plan_of(("amp", ["0", "1"], [TaskCall("TunedAmplitude", run={"max_targets": 2})]))
    summary = running.run(fixed, execution_record=execution("2"))

    assert summary.status_counts == {"succeeded": 2} and summary.batches_executed == 1
    assert batch_calls(backend) == [("0", "1")]


def recorded_telemetry(monkeypatch: pytest.MonkeyPatch) -> list[BatchTelemetry]:
    """How every batch of the runs that follow ended, as its Prefect task run would show."""
    seen: list[BatchTelemetry] = []

    class Recorded(BatchObserver):
        @override
        def run(self, *, report: Callable[[Any], BatchTelemetry], **kwargs: Any) -> Any:
            result = super().run(report=report, **kwargs)
            seen.append(report(result))
            return result

    monkeypatch.setattr(session_module, "BatchObserver", Recorded)
    return seen


@QIDS
def test_a_batch_whose_inputs_expire_before_it_measures_is_not_run(
    tmp_path: Path, qids: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, backend, store = Clock(), Recording(), WorkerReads()
    calibration(into=store, q0=5.0, q1=5.0)
    clock.t = 0.0
    running, _ = fused(store, tmp_path, backend=backend, clock=clock)
    publish = plan_of(("f", qids, [TaskCall("CheckFreq", ttl_s=2.0)]))
    assert running.run(publish, execution_record=execution()).status_counts == {
        "succeeded": len(qids)
    }

    def slow() -> None:
        clock.t += 1.5

    store.read_hook = slow
    seen = recorded_telemetry(monkeypatch)
    probe = plan_of(("late", qids, [TaskCall("CheckAmplitude", update_params=False)]))
    summary = running.run(probe, execution_record=execution("2"))

    assert summary.batches_executed == 0
    assert seen and {t.outcome for t in seen} == {"not_run"}, seen
    assert all("expire" in t.message for t in seen)


@QIDS
def test_a_batch_stopped_before_it_measures_is_cancelled(
    tmp_path: Path, qids: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()

    def holds(task_name: str, _qid: str) -> None:
        if task_name == "CheckAmplitude":
            entered.set()
            release.wait(5.0)

    class InterruptsWhileChecked(CheckFreq):
        name = "InterruptsWhileChecked"

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            entered.wait(5.0)
            raise KeyboardInterrupt

    monkeypatch.setitem(TASKS, "InterruptsWhileChecked", InterruptsWhileChecked)
    store, backend = calibration(q0=5.0, q1=5.0, q2=5.0), with_capabilities(Checks(holds))
    running, history = fused(store, tmp_path, backend=backend)
    seen = recorded_telemetry(monkeypatch)
    plan = plan_of(
        ("a", qids, [TaskCall("CheckAmplitude")]),
        ("stop", ["2"], [TaskCall("InterruptsWhileChecked")]),
    )

    with pytest.raises(KeyboardInterrupt):
        running.run(plan, execution_record=execution())
    release.set()

    # The amplitude batch, held in the backend's check, never measured.
    eventually(lambda: len(seen) == 1)
    assert seen[0].outcome == "cancelled", seen
    assert [e for e in runs(backend) if "CheckAmplitude" in e] == []
    assert all(history.final("CheckAmplitude", q).status == TaskStatusModel.FAILED for q in qids)


def test_re_suspecting_a_remembered_write_keeps_every_other_one(tmp_path: Path) -> None:
    running, _ = session(calibration(q0=5.0), tmp_path)
    key, bound = ("0", FREQ), MAX_UNVERIFIED_TASKS_PER_KEY
    for i in range(bound):
        running.suspect({key: f"task-{i}"}, by=f"op{i}")

    running.suspect({key: "task-3"}, by="again")

    remembered = running.unverified_writes.get(key).tasks
    assert len(remembered) == bound
    assert list(remembered) == [f"task-{i}" for i in range(bound)]
    assert remembered["task-3"] == "again"
    # A new one still makes room by dropping the oldest.
    running.suspect({key: "task-new"}, by="new")
    assert len(remembered) == bound and "task-0" not in remembered
