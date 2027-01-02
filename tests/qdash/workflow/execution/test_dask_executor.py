"""V2 batches in Dask worker processes: isolation, outcomes, sessions, and safety.

Every test runs a real multiprocess ``LocalCluster`` (one thread per worker, no task
replay). Worker processes share the calibration state through a file-backed store and
log what they measure to a file, so the test sees each process's measurements.
"""

from __future__ import annotations

import gc
import os
import re
import shutil
import signal
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psutil
import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, MuxMappingSnapshot
from qdash.common.scheduling_policies import BUILTIN_SCHEDULING_POLICIES
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import OutputParameterSpec
from qdash.repository.calibration_state import CalibrationTarget, CalibrationWriteOptions
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.workflow.core import TaskCall
from qdash.workflow.core.policy import PluginPolicy
from qdash.workflow.execution import dask_cluster as dask_runner
from qdash.workflow.execution import dask_executor, run_segments
from qdash.workflow.execution.dask_cluster import (
    active_dask_scheduler_address,
    dask_client,
    persistent_dask_cluster,
)
from qdash.workflow.execution.dask_executor import (
    DaskBatchExecutor,
    DaskBatchOutcome,
    DaskBatchRequest,
    PlannedOp,
)
from qdash.workflow.execution.execution_fence import (
    ExecutionFence,
    HardwareTaskReplayError,
    cancel_execution,
    execution_fence_dir,
    hold_execution_fence,
)
from qdash.workflow.execution.session import (
    QUARANTINE_NOTE_KEY,
    ExecutionSession,
    SessionFingerprint,
)
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning import FilterPlanInput, StepPlanInput, plan_from_steps
from qdash.workflow.planning.graph import lower_calibration_spec
from qdash.workflow.planning.registry import resolve_scheduling_policy

from ..core.fakes import FREQ, READOUT, FakeBackend, FakeModes, MisdeclaredAmplitude, TunedAmplitude
from ..core.helpers import LastTargetFirst
from ._dask_fakes import (
    REGISTRY,
    ChangesOutputs,
    FakeWorkerFactory,
    LoggingBackend,
    Measured,
    SharedCalibrationStateStore,
    UnsendableWorkerFactory,
    read_log,
)
from .test_session import CHIP, PROJECT, USER, History, disjoint_device, eventually, execution

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from qdash.workflow.core import CalibrationPlan

distributed = pytest.importorskip("distributed")

pytestmark = pytest.mark.xdist_group("dask_executor")


def _cluster(n_workers: int) -> Any:
    return distributed.LocalCluster(
        n_workers=n_workers,
        threads_per_worker=1,
        processes=True,
        # No replay of a task whose worker died; any free port for its HTTP server.
        scheduler_kwargs={"allowed_failures": 0},
        dashboard_address=":0",
    )


def _quiet_cluster(**settings: Any) -> Any:
    """The shared cluster ``persistent_dask_cluster`` starts, on any free HTTP port."""
    return distributed.LocalCluster(**{**settings, "dashboard_address": ":0"})


@pytest.fixture(scope="module")
def two_workers() -> Generator[Any]:
    """A client on a cluster of two worker processes, shared by the module's tests."""
    with _cluster(2) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        yield client


@pytest.fixture(scope="module")
def one_worker() -> Generator[Any]:
    """A client on a cluster of one worker process, shared by the module's tests."""
    with _cluster(1) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        yield client


@pytest.fixture
def fences() -> Generator[str]:
    with execution_fence_dir() as directory:
        yield directory


@dataclass
class Lab:
    """A test's shared store, log and worker factory, all under ``root``; ``options`` are
    the worker factory's failure flags."""

    root: Path
    options: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.store = SharedCalibrationStateStore(str(self.root / "store.json"))
        for qid in ("0", "1", "2", "3"):
            target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
            self.store.seed(target, {FREQ: {"value": 5.0, "unit": ""}})
        self.factory = FakeWorkerFactory(
            str(self.root / "store.json"), str(self.root / "log"), **self.options
        )

    def log(self, kind: str | None = None) -> list[list[Any]]:
        """Logged events as ``[pid, time, kind, ...]``, of ``kind`` only when given."""
        events = read_log(str(self.root / "log"))
        return [event for event in events if kind is None or event[2] == kind]

    def at(self, kind: str, qid: str, delay: float) -> float:
        """When the measurement of ``qid`` lasting ``delay`` logged ``kind``."""
        return next(e[1] for e in self.log(kind) if e[3] == qid and e[4] == delay)

    def write(self, qid: str, name: str, value: float, unit: str = "GHz") -> None:
        options = CalibrationWriteOptions(username="bob", source="workflow")
        target = CalibrationTarget(PROJECT, CHIP, qid, "qubit")
        self.store.apply_parameters(target, {name: {"value": value, "unit": unit}}, options)

    def revision(self, qid: str, name: str) -> int:
        read = self.store.read_parameters_with_revisions(
            CalibrationTarget(PROJECT, CHIP, qid, "qubit")
        )
        assert read is not None
        return read[1][name]


def execute(
    executor: DaskBatchExecutor, request: DaskBatchRequest, **options: Any
) -> DaskBatchOutcome:
    """Run ``request`` on a worker process and wait for its outcome, as the driver follows
    a batch it sent; one that could not be sent comes back as a failure before the
    hardware."""
    try:
        future = executor.submit(request, **options)
    except Exception as err:
        return DaskBatchOutcome(
            request.batch_id, -1, error_type=type(err).__name__, error_message=str(err)
        )
    return executor.outcome(request, future)


def session(lab: Lab, remote: DaskBatchExecutor | None, **kwargs: Any) -> ExecutionSession:
    kwargs.setdefault("max_workers", 2)
    kwargs.setdefault("session_reuse", "safe")
    return ExecutionSession(
        FakeBackend(),
        state_store=lab.store,
        history=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository(), None),
        username=USER,
        chip_id=CHIP,
        calib_dir=str(lab.root),
        task_registry=REGISTRY,
        device=disjoint_device(),
        batch_executor=remote,
        **kwargs,
    )


def plan(*steps: tuple[str, list[str], list[TaskCall]]) -> CalibrationPlan:
    inputs = [StepPlanInput(name, tuple(sites), tuple(calls)) for name, sites, calls in steps]
    return plan_from_steps(inputs, REGISTRY, backend=FakeBackend())


def measured(delay: float, call_id: str | None = None) -> TaskCall:
    return TaskCall("Measured", call_id=call_id, run={"delay": delay})


def test_parallel_batches_run_in_worker_processes_of_their_own(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(two_workers, lab.factory, fences))

    summary = running.run(plan(("m", ["0", "2"], [measured(0.5)])), execution_record=execution())

    assert summary.ok and len(summary.worker_runs) == 2
    pids = {run.worker_pid for run in summary.worker_runs}
    assert len(pids) == 2 and os.getpid() not in pids
    # Each worker process is a Dask worker of its own, named by its ID.
    ids = {run.worker_id for run in summary.worker_runs}
    assert len(ids) == 2 and all(worker_id and worker_id.startswith("Worker-") for worker_id in ids)
    assert set(summary.worker_ids) == ids and set(summary.worker_pids) == pids
    # They measured at once, each in its own process.
    assert {event[0] for event in lab.log("start")} == pids
    assert lab.at("start", "2", 0.5) < lab.at("end", "0", 0.5)
    assert lab.at("start", "0", 0.5) < lab.at("end", "2", 0.5)


def test_a_finished_batch_releases_what_follows_it_without_waiting_for_others(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(two_workers, lab.factory, fences))
    steps = plan(
        ("fast", ["0"], [measured(0.05, "fast")]),
        ("slow", ["2"], [measured(1.5, "slow")]),
        ("next", ["0"], [measured(0.0, "next")]),
    )

    summary = running.run(steps, execution_record=execution())

    assert summary.ok
    # Qubit 0's second measurement ran to its end while qubit 2 still measured.
    assert lab.at("end", "0", 0.0) < lab.at("end", "2", 1.5)


@pytest.mark.parametrize("policy", [*BUILTIN_SCHEDULING_POLICIES, "custom"])
def test_filters_decide_alike_in_this_process_and_on_dask_workers(
    tmp_path: Path, two_workers: Any, fences: str, policy: str
) -> None:
    """Nothing is published, so only what each op sent back can decide.
    Qubits 0 and 2 are at 5.0, qubit 1 is at 4.5 and the fit of qubit 3 fails."""

    def step(step_id: str, task: str) -> StepPlanInput:
        call = TaskCall(task, update_params=False)
        return StepPlanInput(step_id, ("0", "1", "2", "3"), (call,))

    def run(name: str, remote: bool) -> tuple[Any, ...]:
        (tmp_path / name).mkdir()
        lab = Lab(tmp_path / name)
        lab.write("1", FREQ, 4.5, unit="")
        lab.write("3", FREQ, -1.0, unit="")
        executor = DaskBatchExecutor(two_workers, lab.factory, fences) if remote else None
        steps = plan_from_steps(
            [
                step("freq", "RejectsNegative"),
                FilterPlanInput("ok", "status", "freq", ("RejectsNegative",)),
                FilterPlanInput(
                    "high",
                    "metric",
                    "freq",
                    ("RejectsNegative",),
                    call_id="RejectsNegative",
                    metric=FREQ,
                    threshold=5.0,
                ),
                step("after", "CheckFreq"),
            ],
            REGISTRY,
            backend=FakeBackend(),
        )
        ordered_by = (
            PluginPolicy(LastTargetFirst())
            if policy == "custom"
            else resolve_scheduling_policy(policy)
        )
        summary = session(lab, executor).run(steps, execution_record=execution(), policy=ordered_by)
        assert bool(summary.worker_pids) is remote
        return (
            {
                op.op_id: (op.status, {name: o["value"] for name, o in op.output.items()})
                for op in summary.op_results
            },
            dict(summary.excluded_ops),
            {key: record.model_dump() for key, record in summary.filter_results.items()},
            dict(summary.status_counts),
            sorted(summary.failed_ops),
        )

    local, remote = run("local", remote=False), run("dask", remote=True)

    assert local == remote
    _, excluded, filters, _, failed = local
    assert set(excluded) == {"after:CheckFreq@1", "after:CheckFreq@3"}
    assert filters["ok"]["eligible_qids"] == ["0", "1", "2"]
    assert filters["high"]["eligible_qids"] == ["0", "2"]
    assert failed == ["freq:RejectsNegative@3"]


def test_the_store_ends_alike_in_this_process_and_on_dask_workers(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    """A refined frequency leaves the pulse measured at the old one usable and on record."""
    calls = [
        TaskCall("TunePulse"),
        TaskCall("CheckFreq", run={"detuning": 0.5}),
        TaskCall("UsePulse"),
        TaskCall("TunePulse", call_id="again"),
    ]

    def run(name: str, remote: bool) -> tuple[Any, ...]:
        (tmp_path / name).mkdir()
        lab = Lab(tmp_path / name)
        executor = DaskBatchExecutor(two_workers, lab.factory, fences) if remote else None
        running = session(lab, executor)
        summary = running.run(plan(("s", ["0", "2"], calls)), execution_record=execution())
        assert bool(summary.worker_pids) is remote
        assert summary.status_counts == {"succeeded": 8}, summary.errors
        store = running.store
        return tuple(
            (key, r.value, r.version, dict(store.ancestry(key)), r.invalidated_by)
            for key in store.values()
            if (r := store.current(key)) is not None
        )

    local, remote = (
        {key: record for key, *record in run(name, remote=name == "dask")}
        for name in ("local", "dask")
    )

    assert local == remote
    freq, pulse = ("0", FREQ), ("0", "pulse")
    assert local["0", "echo"] == [pytest.approx(0.6), 1, {freq: 1, pulse: 1}, None]
    # Tuned again from the pulse measured at the old frequency.
    assert local[pulse] == [pytest.approx(0.7), 2, {freq: 1}, None]


def test_a_worker_reuses_its_session_while_the_fingerprint_holds(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)
    one = plan(("m", ["0"], [measured(0.0)]))
    runs = iter(range(100))

    def run_once() -> tuple[int, bool]:
        summary = running.run(one, execution_record=execution(f"run-{next(runs)}"))
        [worker_run] = summary.worker_runs
        return worker_run.worker_pid, worker_run.session_recreated

    pid, first = run_once()
    assert first
    assert run_once() == (pid, False)
    # A changed hardware setting: the session is set up again with it.
    lab.write("0", "control_frequency", 7.0)
    assert run_once() == (pid, True)
    assert run_once() == (pid, False)
    # A barrier set the hardware up: every worker sets its session up again.
    running.invalidate_hardware_session()
    assert run_once() == (pid, True)
    assert run_once() == (pid, False)


def test_a_policy_boundary_keeps_the_workers_and_their_sessions(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)
    spec = CalibrationSpec.model_validate(
        {
            "spec_version": 4,
            "targets": {"qids": ["0"]},
            "steps": [
                {
                    "type": "OneQubit",
                    "step_id": policy,
                    "scheduling_policy": policy,
                    "tasks": [{"name": "Measured", "run": {"delay": 0.0}}],
                }
                for policy in BUILTIN_SCHEDULING_POLICIES
            ],
        }
    )
    ids = iter(range(100))

    result = run_segments(
        lower_calibration_spec(
            spec,
            step_targets={policy: ["0"] for policy in BUILTIN_SCHEDULING_POLICIES},
            task_registry=REGISTRY,
            backend=FakeBackend(),
        ),
        running,
        execution_factory=lambda _segment: nullcontext(execution(f"run-{next(ids)}")),
    )

    summaries = [outcome.summary for outcome in result.outcomes]
    runs = [run for summary in summaries if summary is not None for run in summary.worker_runs]
    assert result.ok and len(runs) == len(BUILTIN_SCHEDULING_POLICIES)
    assert len({run.worker_pid for run in runs}) == 1
    # Only the first batch sets the worker's session up.
    assert [run.session_recreated for run in runs] == [True, False, False, False]


def request(
    lab: Lab,
    executor: DaskBatchExecutor | None,
    task: str,
    *,
    site: str = "0",
    run: dict[str, Any] | None = None,
    expected: tuple[tuple[tuple[str, str], tuple[bool, int]], ...] = (),
    session_id: str = "test-session",
    reuse: str = "safe",
    fences: str = "",
    update_params: bool = True,
) -> DaskBatchRequest:
    """A request to run ``task`` on ``site``, bound to the ``expected`` states, as the
    driver plans it."""
    call = TaskCall(task, run=run, update_params=update_params)
    [op] = plan(("s", [site], [call])).ops
    fence = executor.fence_path() if executor is not None else _fence(fences)
    return DaskBatchRequest(
        batch_id=f"b-{uuid.uuid4().hex}",
        mode=op.mode,
        task_name=task,
        sites=(site,),
        op_ids=(op.op_id,),
        task_params=op.task_params(),
        update_params=op.update_params,
        fingerprint=SessionFingerprint(CHIP, op.mode, "null", (site,), ()),
        session_id=session_id,
        session_epoch=0,
        session_reuse=reuse,  # ty: ignore[invalid-argument-type]
        fence_path=fence,
        expected=expected,
        expected_hw=(),
        execution_id="20261231-001",
        username=USER,
        chip_id=CHIP,
        project_id=PROJECT,
        calib_dir=str(lab.root),
        upstream_task_ids={},
        execution_state=execution().state,
        worker_factory=lab.factory,
        planned=(PlannedOp.of(op),),
    )


def _fence(fences: str) -> str:
    """A fence a driver made, for worker code run in the test process."""
    path = Path(fences) / uuid.uuid4().hex
    path.touch(mode=0o600)
    return str(path)


def written(outcome: DaskBatchOutcome, name: str) -> tuple[Any, int]:
    [op] = outcome.ops
    assert op.success and op.calibration_write is not None
    return op.calibration_write.updated_values[name]["value"], op.calibration_write.revisions[name]


def test_a_worker_reads_what_another_worker_wrote(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(two_workers, lab.factory, fences)
    first_worker, second_worker = sorted(two_workers.scheduler_info()["workers"])[:2]
    before = ((("0", FREQ), (True, lab.revision("0", FREQ))),)

    wrote = execute(
        executor,
        request(lab, executor, "CheckFreq", run={"detuning": 1.0}, expected=before),
        workers=[first_worker],
    )
    value, revision = written(wrote, FREQ)
    assert value == 6.0
    after = ((("0", FREQ), (True, revision)),)
    read = execute(
        executor, request(lab, executor, "CheckAmplitude", expected=after), workers=[second_worker]
    )

    assert read.worker_pid != wrote.worker_pid
    assert written(read, "amplitude")[0] == 0.6
    # Bound to the revision before the first write: refused before it measures.
    measured_before = len(lab.log("run"))
    stale = execute(
        executor, request(lab, executor, "CheckAmplitude", expected=before), workers=[second_worker]
    )
    assert stale.stale and stale.ops == () and not stale.started_hardware
    assert len(lab.log("run")) == measured_before


def test_a_batch_never_starts_twice(tmp_path: Path, two_workers: Any, fences: str) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(two_workers, lab.factory, fences)
    once = request(lab, executor, "Measured")

    assert execute(executor, once).ops[0].success
    again = execute(executor, once)

    assert again.ambiguous and again.error_type == "HardwareTaskReplayError"
    assert again.ops == () and not again.started_hardware
    assert len(lab.log("start")) == 1
    # A batch revoked before it started never starts either; one that started stays so.
    revoked = request(lab, executor, "Measured")
    assert executor.revoke(revoked.fence_path)
    assert execute(executor, revoked).error_type == "HardwareTaskReplayError"
    assert not executor.revoke(once.fence_path)
    assert len(lab.log("start")) == 1


def test_a_worker_that_dies_is_never_replayed_and_its_resources_are_quarantined(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path)
    with _cluster(2) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        running = session(lab, DaskBatchExecutor(client, lab.factory, fences))
        record = execution()
        steps = plan(("crash", ["0"], [TaskCall("Crash")]), ("ok", ["2"], [measured(0.1, "ok")]))

        summary = running.run(steps, execution_record=record)

    engine = running.scheduler
    assert engine is not None
    assert engine.status("crash:Crash@0") == "ambiguous"
    assert engine.status("ok:ok@2") == "succeeded"
    assert summary.quarantined_resources and not summary.ok
    assert "KilledWorker" in summary.errors["crash:Crash@0"]
    assert len([e for e in lab.log("start") if e[3] == "0"]) == 1
    assert record.state.note.extra[QUARANTINE_NOTE_KEY]


def interrupt_when(
    lab: Lab, kind: str, qid: str, *, before: Callable[[], None] | None = None
) -> threading.Thread:
    """A thread that interrupts the main thread once ``qid`` logged ``kind`` (running
    ``before`` first, when given)."""

    def watch() -> None:
        deadline = time.monotonic() + 20.0
        while not any(event[3] == qid for event in lab.log(kind)):
            if time.monotonic() > deadline:
                return
            time.sleep(0.02)
        if before is not None:
            before()
        os.kill(os.getpid(), signal.SIGINT)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return thread


def test_an_interrupted_run_keeps_the_session_idle_until_its_workers_finished(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences))
    # One worker process: qubit 2's batch waits for qubit 0's, which measures for 2 s.
    steps = plan(("slow", ["0"], [measured(2.0, "slow")]), ("queued", ["2"], [measured(0.0)]))
    watcher = interrupt_when(lab, "start", "0")

    with pytest.raises(KeyboardInterrupt):
        running.run(steps, execution_record=execution())
    watcher.join()

    with pytest.raises(RuntimeError, match="abandoned workers"):
        running.ensure_idle()
    eventually(lambda: not running._unfinished)
    running.ensure_idle()
    # Qubit 0 was measuring: quarantined. Qubit 2 never started, and never will.
    assert running.quarantined
    assert not [event for event in lab.log("start") if event[3] == "2"]
    for resource in sorted(running.quarantined):
        running.release_quarantine(resource)
    again = running.run(plan(("again", ["2"], [measured(0.0)])), execution_record=execution("2"))
    assert again.ok


def test_runs_inside_a_persistent_cluster_share_it(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test session replaces Prefect, so prefect-dask, which the scope needs, is unseen.
    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "LocalCluster", _quiet_cluster)
    lab = Lab(tmp_path)
    one = plan(("m", ["0"], [measured(0.0)]))
    addresses: list[str] = []

    with persistent_dask_cluster(n_workers=2):
        address = active_dask_scheduler_address()
        for number in (1, 2):
            with dask_client() as client:
                addresses.append(client.scheduler.address)
                running = session(lab, DaskBatchExecutor(client, lab.factory, fences))
                summary = running.run(one, execution_record=execution(f"p-{number}"))
                assert summary.ok and summary.worker_runs

    assert address is not None and addresses == [address, address]


# --- Regressions: interrupts, lost outcomes, and the worker's own checks -------------


@pytest.fixture
def in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run worker code in the test process, on a session cache of the test's own."""
    monkeypatch.setattr(dask_executor, "_sessions", {})
    monkeypatch.setattr(dask_executor, "_unclosed", [])


def stored_freq(lab: Lab, qid: str) -> tuple[Any, int]:
    read = lab.store.read_parameters_with_revisions(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
    assert read is not None
    return read[0][FREQ]["value"], read[1][FREQ]


def test_an_interrupt_with_one_driver_thread_waits_for_the_batch_in_its_worker(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)
    before = stored_freq(lab, "0")
    watcher = interrupt_when(lab, "start", "0")

    with pytest.raises(KeyboardInterrupt):
        running.run(plan(("slow", ["0"], [measured(1.5, "slow")])), execution_record=execution())
    watcher.join()

    # Still measuring in its worker: the session refuses to go on until it finished there.
    with pytest.raises(RuntimeError, match="abandoned workers"):
        running.ensure_idle()
    eventually(lambda: any(event[3] == "0" for event in lab.log("end")))
    eventually(lambda: not running._unfinished)
    running.ensure_idle()
    assert running.quarantined
    # Cancelled before it began writing: its result never reached the database.
    assert stored_freq(lab, "0") == before


def test_a_write_whose_outcome_was_lost_is_held_unverified(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path, {"die_after_write": True})
    with _cluster(1) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        running = session(lab, DaskBatchExecutor(client, lab.factory, fences), max_workers=1)
        steps = plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 1.0})]))

        summary = running.run(steps, execution_record=execution())

    assert not summary.ok and summary.quarantined_resources
    # The worker wrote 6.0 and died before reporting it: held, but never as verified.
    assert stored_freq(lab, "0")[0] == 6.0
    held = running.store.current(("0", FREQ))
    assert held is not None and held.value == 6.0 and held.invalidated_by is not None


def test_a_worker_never_refines_a_write_that_was_not_verified(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path, {"lose_first_ack": True})
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)

    def refine(step: str, **fields: Any) -> tuple[str, list[str], list[TaskCall]]:
        return step, ["0"], [TaskCall("Measured", run={"detuning": 1.0}, **fields)]

    summary = running.run(
        plan(refine("f", on_failure="continue"), refine("g")), execution_record=execution()
    )
    again = running.run(plan(refine("h")), execution_record=execution("2"))

    reason = (
        "input parameter invalidated: qubit_frequency@0 (by f:Measured@0: written but not verified)"
    )
    assert summary.status_counts == {"failed": 1, "ready": 1}
    assert summary.errors["g:Measured@0"] == reason
    assert again.status_counts == {"ready": 1} and again.errors["h:Measured@0"] == reason
    # The worker measured once, and nothing was published on top of what it wrote.
    assert len(summary.worker_runs) == 1 and not again.worker_runs
    assert len(lab.log("start")) == 1 and stored_freq(lab, "0")[0] == 6.0


@pytest.mark.usefixtures("in_process")
def test_a_state_changed_while_the_session_was_set_up_is_not_measured(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path, {"connect_delay": 1.0})
    before = ((("0", FREQ), (True, lab.revision("0", FREQ))),)

    def write_while_connecting() -> None:
        eventually(lambda: bool(lab.log("connect")))
        lab.write("0", FREQ, 9.0)

    writer = threading.Thread(target=write_while_connecting)
    writer.start()
    outcome = dask_executor.execute_dask_batch(
        request(lab, None, "Measured", expected=before, reuse="none", fences=fences)
    )
    writer.join()

    assert outcome.stale and outcome.session_recreated and not outcome.started_hardware
    assert not lab.log("start")


HW = "control_frequency"
"""A hardware setting the backend session is set up with."""


def bound_request(lab: Lab, fences: str) -> DaskBatchRequest:
    """A request bound to an input and to a hardware setting of qubit 0."""
    bound = request(
        lab,
        None,
        "Measured",
        expected=((("0", FREQ), (True, lab.revision("0", FREQ))),),
        fences=fences,
        update_params=False,
    )
    return replace(bound, expected_hw=((("0", HW), (True, lab.revision("0", HW))),))


@pytest.mark.usefixtures("in_process")
def test_only_a_session_set_up_again_has_its_states_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fences: str
) -> None:
    lab = Lab(tmp_path)
    lab.write("0", HW, 5.0)
    events: list[str] = []
    read_snapshot, set_up = dask_executor.read_snapshot, dask_executor._set_up

    def read(store: Any, project_id: Any, chip_id: str, expected: Any) -> Any:
        [((_, name), _)] = expected
        events.append(name)
        return read_snapshot(store, project_id, chip_id, expected)

    def setting_up(worker: Any, batch: DaskBatchRequest) -> bool:
        recreated = set_up(worker, batch)
        events.append("recreated" if recreated else "reused")
        return recreated

    monkeypatch.setattr(dask_executor, "read_snapshot", read)
    monkeypatch.setattr(dask_executor, "_set_up", setting_up)

    first = dask_executor.execute_dask_batch(bound_request(lab, fences))
    assert first.session_recreated and first.ops[0].success
    assert events == [HW, FREQ, "recreated", HW, FREQ]

    events.clear()
    second = dask_executor.execute_dask_batch(bound_request(lab, fences))
    assert not second.session_recreated and second.ops[0].success
    assert events == [HW, FREQ, "reused"]


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize("changed", [HW, FREQ])
def test_a_state_changed_by_the_time_the_session_is_up_again_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fences: str, changed: str
) -> None:
    lab = Lab(tmp_path)
    lab.write("0", HW, 5.0)
    set_up = dask_executor._set_up

    def setting_up(worker: Any, batch: DaskBatchRequest) -> bool:
        recreated = set_up(worker, batch)
        lab.write("0", changed, 9.0)
        return recreated

    monkeypatch.setattr(dask_executor, "_set_up", setting_up)
    outcome = dask_executor.execute_dask_batch(bound_request(lab, fences))

    assert outcome.session_recreated and not outcome.started_hardware and outcome.ops == ()
    assert (outcome.hw_stale, outcome.stale) == (changed == HW, changed == FREQ)
    assert not lab.log("start")


@pytest.mark.usefixtures("in_process")
def test_a_task_that_would_publish_elsewhere_is_neither_measured_nor_written(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    before = stored_freq(lab, "0")
    planned = request(lab, None, "Measured", fences=fences)
    elsewhere = replace(
        planned,
        planned=(replace(planned.planned[0], writes=frozenset({("0", "other")})),),
    )

    refused = dask_executor.execute_dask_batch(elsewhere)

    assert refused.error_type == "RuntimeError" and "not measured" in refused.error_message
    assert not refused.ambiguous and not refused.started_hardware and not lab.log("start")
    # A task that starts publishing more while it measures writes nothing.
    monkeypatch.setattr(ChangesOutputs, "output_spec", dict(ChangesOutputs.output_spec))
    changed = dask_executor.execute_dask_batch(request(lab, None, "ChangesOutputs", fences=fences))
    assert not any(op.success for op in changed.ops) and not changed.applied
    assert stored_freq(lab, "0") == before


def test_two_sessions_never_share_a_worker_session(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(one_worker, lab.factory, fences)
    first, second = (session(lab, executor, max_workers=1) for _ in range(2))
    one = plan(("m", ["0"], [measured(0.0)]))
    runs = iter(range(100))

    def recreated(running: ExecutionSession) -> bool:
        summary = running.run(one, execution_record=execution(f"s-{next(runs)}"))
        return summary.worker_runs[0].session_recreated

    assert [recreated(first), recreated(first)] == [True, False]
    # The same worker, the same epoch, but another session: set up again.
    assert [recreated(second), recreated(second)] == [True, False]
    second.invalidate_hardware_session()
    assert recreated(second)


def test_a_recreate_callback_is_refused_with_a_batch_executor(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(None, lab.factory, str(tmp_path))

    with pytest.raises(ValueError, match="recreate callback cannot run with a batch_executor"):
        session(lab, executor, recreate=lambda _backend, _fingerprint: None)


@pytest.mark.usefixtures("in_process")
def test_a_backend_that_fails_to_close_blocks_every_later_session(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path, {"fail_disconnect": True})

    first = dask_executor.execute_dask_batch(request(lab, None, "Measured", fences=fences))
    failed = dask_executor.execute_dask_batch(
        request(lab, None, "Measured", session_id="other", fences=fences)
    )
    blocked = dask_executor.execute_dask_batch(
        request(lab, None, "Measured", session_id="third", fences=fences)
    )

    assert first.ops[0].success
    # It may still hold the hardware: no session opens, nothing measures, while it is open.
    for refused in (failed, blocked):
        assert refused.error_type == "UnclosedSessionError" and not refused.ambiguous
        assert "ConnectionError" in refused.error_message and not refused.started_hardware
    assert len(lab.log("connect")) == 1 and len(lab.log("start")) == 1
    assert len(dask_executor._unclosed) == 1 and not dask_executor._sessions


@pytest.mark.usefixtures("in_process")
def test_a_session_that_failed_to_close_is_closed_again_as_the_worker_exits(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path, {"fail_disconnect": True})
    dask_executor.execute_dask_batch(request(lab, None, "Measured", fences=fences))
    refused = dask_executor.execute_dask_batch(
        request(lab, None, "Measured", session_id="other", fences=fences)
    )
    assert refused.error_type == "UnclosedSessionError"
    [unclosed] = dask_executor._unclosed
    backend = unclosed.resources.backend
    assert isinstance(backend, LoggingBackend)
    attempts = len(lab.log("disconnect"))

    # The fault clears; no batch comes, and the worker exits.
    backend.fail_disconnect = False
    dask_executor._close_sessions()

    assert len(lab.log("disconnect")) == attempts + 1
    assert not dask_executor._unclosed and not dask_executor._sessions


@pytest.mark.usefixtures("in_process")
def test_a_worker_closes_its_sessions_when_it_exits(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    dask_executor.execute_dask_batch(request(lab, None, "Measured", fences=fences))
    assert dask_executor._teardown_registered

    dask_executor._close_sessions()

    assert len(lab.log("disconnect")) == 1 and not dask_executor._sessions


def test_a_failure_before_the_hardware_is_not_ambiguous(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path, {"fail_reads": True})
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)

    summary = running.run(plan(("m", ["0"], [measured(0.0)])), execution_record=execution())

    engine = running.scheduler
    assert engine is not None
    [op] = engine.ops()
    assert engine.status(op.op_id) == "failed" and "OSError" in summary.errors[op.op_id]
    assert summary.quarantined_resources == () and summary.batches_executed == 0
    assert not lab.log("start")


def test_an_outcome_for_another_batch_is_lost(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(None, lab.factory, fences)
    asked = request(lab, executor, "Measured")

    class Answered:
        def result(self) -> DaskBatchOutcome:
            return DaskBatchOutcome("another-batch", 1)

    unstarted = request(lab, executor, "Measured")
    # Its fence untouched, it never started: revoked, so it never will.
    never_ran = executor.outcome(unstarted, Answered())
    assert not never_ran.lost and not never_ran.ambiguous and never_ran.error_type == "ValueError"
    # A worker started it (and no longer runs it): lost, its device state unknown.
    with hold_execution_fence(asked.fence_path):
        pass

    outcome = executor.outcome(asked, Answered())

    assert outcome.lost and outcome.ambiguous and outcome.batch_id == asked.batch_id
    assert outcome.error_type == "ValueError"


# --- Round 2: workers outliving their client, fences, and history --------------------


@pytest.fixture
def shared_clusters(monkeypatch: pytest.MonkeyPatch) -> None:
    # The test session replaces Prefect, so prefect-dask, which the scope needs, is unseen.
    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "LocalCluster", _quiet_cluster)


@pytest.mark.usefixtures("shared_clusters")
def test_a_worker_that_outlives_its_client_keeps_the_session_from_going_on(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path)
    before = stored_freq(lab, "0")
    with persistent_dask_cluster(n_workers=1):
        with dask_client() as client:
            running = session(lab, DaskBatchExecutor(client, lab.factory, fences), max_workers=1)
            watcher = interrupt_when(lab, "start", "0")
            with pytest.raises(KeyboardInterrupt):
                running.run(
                    plan(("slow", ["0"], [measured(1.5, "slow")])), execution_record=execution()
                )
            watcher.join()

        # The client is gone, yet its worker measures on: nothing may run meanwhile.
        with pytest.raises(RuntimeError, match="abandoned workers"):
            running.ensure_idle()
        eventually(lambda: not running._unfinished)
        assert any(event[3] == "0" for event in lab.log("end"))
        running.ensure_idle()
    assert stored_freq(lab, "0") == before


@pytest.mark.usefixtures("shared_clusters")
def test_a_write_landing_after_its_outcome_was_lost_is_never_verified(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path, {"slow_writes": True})
    with persistent_dask_cluster(n_workers=1):
        with dask_client() as client:
            running = session(lab, DaskBatchExecutor(client, lab.factory, fences), max_workers=1)
            # Interrupted once the worker began writing: it finishes that write.
            watcher = interrupt_when(lab, "write", "store")
            with pytest.raises(KeyboardInterrupt):
                running.run(
                    plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 4.0})])),
                    execution_record=execution(),
                )
            watcher.join()
        eventually(lambda: not running._unfinished)

        assert stored_freq(lab, "0")[0] == 9.0
        held = running.store.current(("0", FREQ))
        assert held is not None and held.value == 9.0 and held.invalidated_by is not None
        # Read again later, it stays unverified.
        running.sync(PROJECT, ["0"])
        again = running.store.current(("0", FREQ))
        assert again is not None and again.invalidated_by is not None


def test_a_later_read_holds_a_lost_write_unverified(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(None, lab.factory, str(tmp_path)))
    running.sync(PROJECT, ["0"])
    key = ("0", FREQ)
    baseline = running.last_revisions[key]
    running.unverified_writes.lose(key, "lost: written but not verified", baseline)

    running.sync(PROJECT, ["0"])
    unchanged = running.store.current(key)
    assert unchanged is not None and unchanged.invalidated_by is None
    assert running.unverified_writes.get(key).lost is not None
    # The lost write lands only now, after a read that found nothing.
    lab.write("0", FREQ, 9.0)
    running.sync(PROJECT, ["0"])

    held = running.store.current(key)
    assert held is not None and held.value == 9.0 and held.invalidated_by is not None
    assert running.unverified_writes.get(key).lost is None


@pytest.mark.usefixtures("in_process")
def test_a_batch_whose_fence_is_gone_neither_measures_nor_writes(tmp_path: Path) -> None:
    lab = Lab(tmp_path, {"connect_delay": 1.0})
    before = stored_freq(lab, "0")
    directory = tmp_path / "fences"
    directory.mkdir()
    batch = request(lab, None, "Measured", reuse="none", fences=str(directory))

    def end_the_scope() -> None:
        eventually(lambda: bool(lab.log("connect")))
        shutil.rmtree(directory)

    ender = threading.Thread(target=end_the_scope)
    ender.start()
    outcome = dask_executor.execute_dask_batch(batch)
    ender.join()

    assert not outcome.started_hardware and not any(op.success for op in outcome.ops)
    assert not lab.log("start") and stored_freq(lab, "0") == before
    statuses = [entry.status for entry in worker_history(lab).get_all()]
    assert TaskStatusModel.COMPLETED not in statuses


def worker_history(lab: Lab) -> Any:
    """The task history of the worker code run in the test process."""
    return dask_executor._sessions[lab.factory].resources.history.task_result_history_repo


@pytest.mark.usefixtures("in_process")
def test_a_task_cancelled_while_it_measures_ends_failed_once(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    before = stored_freq(lab, "0")
    batch = request(lab, None, "Measured", run={"delay": 1.0}, fences=fences)

    def cancel_while_measuring() -> None:
        eventually(lambda: bool(lab.log("start")))
        cancel_execution(batch.fence_path)

    canceller = threading.Thread(target=cancel_while_measuring)
    canceller.start()
    outcome = dask_executor.execute_dask_batch(batch)
    canceller.join()

    assert outcome.started_hardware and not any(op.success for op in outcome.ops)
    assert stored_freq(lab, "0") == before
    entries = worker_history(lab).get_all()
    # One run (the in-memory history keeps each save, where MongoDB updates one record),
    # ended as failed and never completed: it is not left running.
    assert len({entry.task_id for entry in entries}) == 1
    statuses = [entry.status for entry in entries]
    assert statuses[-1] == TaskStatusModel.FAILED
    assert TaskStatusModel.COMPLETED not in statuses


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize(
    "mismatch",
    ["update_params", "site", "op_id", "count"],
)
def test_a_request_whose_plan_is_not_its_batch_is_refused(
    tmp_path: Path, fences: str, mismatch: str
) -> None:
    lab = Lab(tmp_path)
    before = stored_freq(lab, "0")
    batch = request(lab, None, "Measured", fences=fences)
    [op] = batch.planned
    changed = {
        "update_params": replace(op, update_params=False, writes=frozenset()),
        "site": replace(op, sites=("1",)),
        "op_id": replace(op, op_id="other"),
    }
    planned = (op, op) if mismatch == "count" else (changed[mismatch],)

    refused = dask_executor.execute_dask_batch(replace(batch, planned=planned))

    assert refused.error_type == "ValueError" and not refused.ambiguous
    assert not lab.log("start") and stored_freq(lab, "0") == before


def fused_request(
    lab: Lab, task: str, sites: list[str], fences: str, run: dict[str, Any] | None = None
) -> DaskBatchRequest:
    """One request measuring ``task`` (with ``run``) on every one of ``sites`` together, as
    the driver sends a fused batch."""
    parts = [request(lab, None, task, site=site, fences=fences, run=run) for site in sites]
    first = parts[0]
    return replace(
        first,
        sites=tuple(sites),
        op_ids=tuple(part.op_ids[0] for part in parts),
        planned=tuple(part.planned[0] for part in parts),
        fingerprint=replace(first.fingerprint, targets=tuple(sites)),
    )


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize(
    ("task", "options", "why"),
    [
        ("MisdeclaredAmplitude", {}, "batches two_qubit targets, not one_qubit ones"),
        (
            "CheckAmplitude",
            {"max_one_qubit_batch": 1},
            "the backend measures at most 1 one_qubit targets per call, not 2",
        ),
    ],
    ids=["target-kind", "backend-bound"],
)
def test_a_worker_refuses_a_batch_its_task_or_backend_cannot_run_before_measuring(
    tmp_path: Path,
    fences: str,
    monkeypatch: pytest.MonkeyPatch,
    task: str,
    options: dict[str, Any],
    why: str,
) -> None:
    monkeypatch.setitem(REGISTRY, "MisdeclaredAmplitude", MisdeclaredAmplitude)
    lab = Lab(tmp_path, options)

    refused = dask_executor.execute_dask_batch(fused_request(lab, task, ["0", "1"], fences))

    assert refused.error_type == "RuntimeError" and why in refused.error_message
    assert not refused.started_hardware and not refused.ambiguous and not refused.ops
    assert lab.log("batch") == [] and lab.log("connect") == []


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize(
    ("run", "why"),
    [
        ({"max_targets": 1}, "TunedAmplitude batches at most 1 targets, not 2"),
        ({"disjoint": 1}, "needs disjoint resources, which the plan did not keep"),
    ],
    ids=["fewer-targets", "disjoint-resources"],
)
def test_a_worker_refuses_a_batch_its_runner_bounds_tighter_for_its_run(
    tmp_path: Path,
    fences: str,
    monkeypatch: pytest.MonkeyPatch,
    run: dict[str, int],
    why: str,
) -> None:
    # Planned with the runner's defaults (4 qubits, shared resources), run with its own.
    monkeypatch.setitem(REGISTRY, "TunedAmplitude", TunedAmplitude)
    lab = Lab(tmp_path)
    batch = fused_request(lab, "TunedAmplitude", ["0", "1"], fences, run=run)
    assert not any(op.disjoint_resources for op in batch.planned)

    refused = dask_executor.execute_dask_batch(batch)

    assert refused.error_type == "RuntimeError" and why in refused.error_message
    assert not refused.started_hardware and not refused.ops
    assert lab.log("batch") == [] and lab.log("connect") == []


@pytest.mark.usefixtures("in_process")
def test_a_worker_measures_a_batch_the_plan_kept_on_disjoint_resources(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(REGISTRY, "TunedAmplitude", TunedAmplitude)
    lab = Lab(tmp_path)
    batch = fused_request(lab, "TunedAmplitude", ["0", "2"], fences, run={"disjoint": 1})
    planned = tuple(replace(op, disjoint_resources=True) for op in batch.planned)

    measured = dask_executor.execute_dask_batch(replace(batch, planned=planned))

    assert measured.error_type is None and [op.success for op in measured.ops] == [True, True]
    assert [event[3:] for event in lab.log("batch")] == [["CheckAmplitude", ["0", "2"]]]


@pytest.mark.usefixtures("in_process")
def test_a_worker_measures_a_batch_within_its_backend_s_bound(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path, {"max_one_qubit_batch": 2})

    measured = dask_executor.execute_dask_batch(
        fused_request(lab, "CheckAmplitude", ["0", "1"], fences)
    )

    assert measured.error_type is None and [op.success for op in measured.ops] == [True, True]
    assert [event[3:] for event in lab.log("batch")] == [["CheckAmplitude", ["0", "1"]]]


@pytest.mark.usefixtures("in_process")
def test_a_worker_reports_a_batch_cancelled_before_it_measured(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    batch = request(lab, None, "Measured", fences=fences)
    cancel_execution(batch.fence_path)

    refused = dask_executor.execute_dask_batch(batch)

    assert refused.cancelled and not refused.started_hardware
    assert not lab.log("start")


# --- Round 3: fences closed on every path, lost writes, and measure-only history -----


def open_fences(fences: str) -> list[str]:
    """The fences this process still holds open."""
    root = os.path.realpath(fences)
    held = psutil.Process().open_files()
    return [f.path for f in held if os.path.realpath(f.path).startswith(root)]


def test_no_fence_is_left_open_after_a_run(tmp_path: Path, two_workers: Any, fences: str) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(two_workers, lab.factory, fences))

    summary = running.run(plan(("m", ["0", "2"], [measured(0.0)])), execution_record=execution())

    assert summary.ok and open_fences(fences) == []


def test_a_batch_that_cannot_be_sent_fails_and_holds_no_fence(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    factory = UnsendableWorkerFactory(lab.factory.store_path, lab.factory.log_path)
    running = session(lab, DaskBatchExecutor(one_worker, factory, fences), max_workers=1)

    summary = running.run(plan(("m", ["0"], [measured(0.0)])), execution_record=execution())

    assert not summary.ok and summary.quarantined_resources == ()
    assert summary.batches_executed == 0 and not lab.log("start")
    # Never sent, so no worker is left to confirm: the session runs on.
    assert running.unconfirmed_batches() == ()
    running.ensure_idle()
    assert open_fences(fences) == []


def test_a_batch_refused_before_it_is_sent_holds_no_fence(
    tmp_path: Path, one_worker: Any, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), max_workers=1)
    planned = plan(("m", ["0"], [measured(0.0)]))
    # Its task publishes more than planned by the time it would start: never sent.
    monkeypatch.setattr(
        Measured, "output_spec", {**Measured.output_spec, "extra": OutputParameterSpec()}
    )

    summary = running.run(planned, execution_record=execution())

    assert not summary.ok and "publishes elsewhere than planned" in next(
        iter(summary.errors.values())
    )
    assert not lab.log("start") and open_fences(fences) == []


def test_an_interrupted_run_holds_no_fence_once_its_workers_finished(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences))
    steps = plan(("slow", ["0"], [measured(1.0, "slow")]), ("queued", ["2"], [measured(0.0)]))
    watcher = interrupt_when(lab, "start", "0")

    with pytest.raises(KeyboardInterrupt):
        running.run(steps, execution_record=execution())
    watcher.join()
    eventually(lambda: not running._unfinished)

    assert open_fences(fences) == []


def test_a_verified_calibration_clears_an_earlier_lost_write(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    with _cluster(1) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        running = session(lab, DaskBatchExecutor(client, lab.factory, fences), max_workers=1)
        runs = iter(range(100))

        def run_once(*calls: TaskCall) -> Any:
            steps = plan(("s", ["0"], list(calls)))
            return running.run(steps, execution_record=execution(f"v-{next(runs)}"))

        # The worker dies before it writes: its planned write is remembered as lost.
        crashed = run_once(TaskCall("Crash"))
        assert not crashed.ok and running.unverified_writes.get(("0", FREQ)).lost is not None
        for resource in sorted(running.quarantined):
            running.release_quarantine(resource)
        # Calibrated again, and verified: 7.0 at a new revision.
        assert run_once(TaskCall("CheckFreq", run={"detuning": 2.0})).ok
        assert running.unverified_writes.get(("0", FREQ)).lost is None
        # What follows reads the new value as verified and measures with it.
        follows = run_once(TaskCall("CheckAmplitude"))

    assert follows.ok
    frequency = running.store.current(("0", FREQ))
    assert frequency is not None and frequency.value == 7.0 and frequency.invalidated_by is None
    amplitude = running.store.current(("0", "amplitude"))
    assert amplitude is not None and amplitude.value == 0.7


@pytest.mark.usefixtures("in_process")
def test_a_measure_only_task_cancelled_while_it_measures_ends_failed(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path)
    batch = request(lab, None, "Measured", run={"delay": 1.0}, fences=fences, update_params=False)

    def cancel_while_measuring() -> None:
        eventually(lambda: bool(lab.log("start")))
        cancel_execution(batch.fence_path)

    canceller = threading.Thread(target=cancel_while_measuring)
    canceller.start()
    outcome = dask_executor.execute_dask_batch(batch)
    canceller.join()

    assert outcome.started_hardware and not any(op.success for op in outcome.ops)
    entries = worker_history(lab).get_all()
    assert len({entry.task_id for entry in entries}) == 1
    statuses = [entry.status for entry in entries]
    assert statuses[-1] == TaskStatusModel.FAILED
    assert TaskStatusModel.COMPLETED not in statuses


# --- Round 4: closing the executor early, unsendable work, and fence construction ----


@pytest.mark.usefixtures("shared_clusters")
def test_closing_the_executor_before_the_client_keeps_watching_the_worker(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path)
    with persistent_dask_cluster(n_workers=1):
        with dask_client() as client:
            executor = DaskBatchExecutor(client, lab.factory, fences)
            running = session(lab, executor, max_workers=1)
            watcher = interrupt_when(lab, "start", "0")
            with pytest.raises(KeyboardInterrupt):
                running.run(
                    plan(("slow", ["0"], [measured(1.5, "slow")])), execution_record=execution()
                )
            watcher.join()
            executor.close()

        # Executor and client are closed; the worker still measures.
        with pytest.raises(RuntimeError, match="abandoned workers"):
            running.ensure_idle()
        eventually(lambda: not running._unfinished)
        assert any(event[3] == "0" for event in lab.log("end"))
        running.ensure_idle()
    assert open_fences(fences) == []


@pytest.mark.usefixtures("shared_clusters")
def test_closing_the_executor_after_the_client_still_holds_a_late_write_unverified(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path, {"slow_writes": True})
    with persistent_dask_cluster(n_workers=1):
        with dask_client() as client:
            executor = DaskBatchExecutor(client, lab.factory, fences)
            running = session(lab, executor, max_workers=1)
            watcher = interrupt_when(lab, "write", "store")
            with pytest.raises(KeyboardInterrupt):
                running.run(
                    plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 4.0})])),
                    execution_record=execution(),
                )
            watcher.join()
        time.sleep(0.1)
        executor.close()
        eventually(lambda: not running._unfinished)

        held = running.store.current(("0", FREQ))
        assert held is not None and held.value == 9.0 and held.invalidated_by is not None
        for resource in sorted(running.quarantined):
            running.release_quarantine(resource)
        with dask_client() as client:
            running.batch_executor = DaskBatchExecutor(client, lab.factory, fences)
            follows = running.run(
                plan(("a", ["0"], [TaskCall("CheckAmplitude")])), execution_record=execution("2")
            )

    # The unverified 9.0 was never measured from.
    assert not follows.ok and running.store.current(("0", "amplitude")) is None
    assert not [event for event in lab.log("run") if event[3] == "CheckAmplitude"]
    assert open_fences(fences) == []


def test_work_the_driver_cannot_hand_to_a_thread_holds_no_fence(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    closed = ThreadPoolExecutor(max_workers=2)
    closed.shutdown()
    running = session(lab, DaskBatchExecutor(one_worker, lab.factory, fences), executor=closed)
    one = plan(("m", ["0"], [measured(0.0)]))

    for number in range(3):
        with pytest.raises(RuntimeError, match="cannot schedule new futures"):
            running.run(one, execution_record=execution(f"c-{number}"))
        assert open_fences(fences) == []
    assert not lab.log("start")


def test_a_fence_made_twice_fails_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unraisable: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)
    path = str(tmp_path / "fence")
    first = ExecutionFence(path)

    with pytest.raises(FileExistsError):
        ExecutionFence(path)
    gc.collect()

    assert unraisable == []
    first.close()


class LosesTrack(DaskBatchExecutor):
    """An executor that fails while it follows a batch, its outcome never learned."""

    @override
    def submit(self, request: DaskBatchRequest, *, workers: Any = None) -> Any:
        return None

    @override
    def outcome(self, request: DaskBatchRequest, future: Any) -> DaskBatchOutcome:
        self.release(request.fence_path)
        raise ConnectionError("the scheduler stopped answering")


def test_a_batch_the_driver_lost_track_of_fails_closed(tmp_path: Path, fences: str) -> None:
    lab = Lab(tmp_path)
    running = session(lab, LosesTrack(None, lab.factory, fences), max_workers=1)
    steps = plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 2.0})]))

    summary = running.run(steps, execution_record=execution())

    # Ended ambiguous: quarantined, and whatever it may have written is never verified.
    assert not summary.ok and summary.quarantined_resources
    assert running.unverified_writes.get(("0", FREQ)).lost is not None
    assert open_fences(fences) == []


# --- Round 5: closing while a batch is being sent, and outcomes read directly --------


class HeldSubmit:
    """A client whose ``submit`` waits for ``go`` once ``entered`` is set."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.entered, self.go = threading.Event(), threading.Event()

    def submit(self, *args: Any, **kwargs: Any) -> Any:
        self.entered.set()
        assert self.go.wait(timeout=10.0)
        return self.client.submit(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)


def test_closing_while_a_batch_is_being_sent_keeps_its_fence(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    held = HeldSubmit(one_worker)
    executor = DaskBatchExecutor(held, lab.factory, fences)
    batch = request(lab, executor, "Measured", run={"delay": 0.2})
    sent: list[Any] = []
    sender = threading.Thread(target=lambda: sent.append(executor.submit(batch)))
    sender.start()
    assert held.entered.wait(timeout=10.0)

    executor.close()
    # Being sent: its fence stays open, to watch the worker that takes it.
    assert batch.fence_path in executor._in_flight and open_fences(fences)
    held.go.set()
    sender.join()
    outcome = executor.outcome(batch, sent[0])

    assert outcome.ops[0].success
    assert open_fences(fences) == []


def test_a_closed_executor_sends_no_batch(tmp_path: Path, one_worker: Any, fences: str) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(one_worker, lab.factory, fences)
    early = [request(lab, executor, "Measured", site=site) for site in ("0", "1")]
    executor.close()

    with pytest.raises(RuntimeError, match="executor is closed"):
        executor.submit(early[0])
    refused = execute(executor, early[1])
    time.sleep(0.5)

    assert refused.error_type == "RuntimeError" and not refused.ambiguous
    assert not refused.started_hardware and not lab.log("start")
    assert open_fences(fences) == []


def test_outcomes_read_straight_from_their_futures_release_their_fences(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(two_workers, lab.factory, fences)
    batches = [request(lab, executor, "Measured", site=site) for site in ("0", "1", "2")]

    futures = [executor.submit(batch) for batch in batches]
    outcomes = [future.result() for future in futures]
    eventually(lambda: not executor._in_flight)
    executor.close()

    assert all(outcome.ops[0].success for outcome in outcomes)
    assert open_fences(fences) == []


# --- Round 6: revocations meeting releases, duplicate sends, unreadable worker lists --


def paused(
    monkeypatch: pytest.MonkeyPatch, method: str, until: Callable[[ExecutionFence], bool]
) -> threading.Event:
    """Make ``ExecutionFence.<method>`` signal the returned event, then wait for ``until``
    (at most 5 s) before it runs."""
    entered = threading.Event()
    original = getattr(ExecutionFence, method)

    def wait_then_run(fence: ExecutionFence) -> Any:
        entered.set()
        deadline = time.monotonic() + 5.0
        while not until(fence) and time.monotonic() < deadline:
            time.sleep(0.01)
        return original(fence)

    monkeypatch.setattr(ExecutionFence, method, wait_then_run)
    return entered


def in_thread(target: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """``target`` started on a thread, and what it returned or raised once it ends."""
    ended: list[Any] = []

    def run() -> None:
        try:
            ended.append(target())
        except Exception as err:
            ended.append(err)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, ended


def test_a_release_waits_for_the_revocation_it_meets(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(None, lab.factory, fences)
    path = executor.fence_path()
    go = threading.Event()
    entered = paused(monkeypatch, "revoke", lambda _: go.is_set())

    revoking, revoked = in_thread(lambda: executor.revoke(path))
    assert entered.wait(timeout=5.0)
    # The batch's completion releases its fence while the revocation is under way.
    releasing, _ = in_thread(lambda: executor.release(path))
    time.sleep(0.2)
    assert releasing.is_alive()
    go.set()
    revoking.join()
    releasing.join()

    assert revoked == [True]
    assert open_fences(fences) == []


def test_a_fence_closes_only_once_its_revocation_ended(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fence = ExecutionFence(str(Path(fences) / "batch"))
    entered, go = threading.Event(), threading.Event()
    original = ExecutionFence._revoke

    def revoke_when_told(self: ExecutionFence, fd: int) -> bool:
        entered.set()
        go.wait(timeout=5.0)
        return original(self, fd)

    monkeypatch.setattr(ExecutionFence, "_revoke", revoke_when_told)

    revoking, revoked = in_thread(fence.revoke)
    assert entered.wait(timeout=5.0)
    closing, _ = in_thread(fence.close)
    time.sleep(0.2)
    assert closing.is_alive()
    go.set()
    revoking.join()
    closing.join()

    assert revoked == [True]
    assert open_fences(fences) == []


def test_a_released_fence_is_cancelled_when_revoked(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(one_worker, lab.factory, fences)
    batch = request(lab, executor, "Measured")
    assert execute(executor, batch).ops[0].success

    assert executor.revoke(batch.fence_path) is False
    assert Path(f"{batch.fence_path}.cancelled").exists()
    executor.close()
    assert open_fences(fences) == []
    # Its directory gone with the scope that made it: still no error.
    shutil.rmtree(fences)
    assert executor.revoke(batch.fence_path) is False


class MeetsItsCallbacks(DaskBatchExecutor):
    """An executor whose completion callbacks tell when they began releasing a fence."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.finishing: dict[str, threading.Event] = {}

    @override
    def fence_path(self) -> str:
        path = super().fence_path()
        self.finishing[path] = threading.Event()
        return path

    @override
    def _finished(self, fence_path: str, future: Any) -> None:
        self.finishing[fence_path].set()
        super()._finished(fence_path, future)


def interrupt_once_started(lab: Lab, *qids: str) -> threading.Thread:
    """A thread that interrupts the main thread once every one of ``qids`` started."""

    def watch() -> None:
        deadline = time.monotonic() + 20.0
        while not set(qids) <= {event[3] for event in lab.log("start")}:
            if time.monotonic() > deadline:
                return
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGINT)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return thread


def assert_settles_after_interrupt(
    lab: Lab, running: ExecutionSession, fences: str, before: dict[str, Any]
) -> None:
    """The batch still measuring keeps the session busy until it ended in its worker; then
    every resource it used is quarantined, nothing it measured was written, and no fence
    is left open."""
    with pytest.raises(RuntimeError, match="abandoned workers"):
        running.ensure_idle()
    eventually(lambda: not running._unfinished)
    running.ensure_idle()
    assert running.quarantined
    assert {qid: stored_freq(lab, qid) for qid in before} == before
    assert open_fences(fences) == []


def test_an_interrupt_revoking_a_batch_as_it_completes_still_settles_the_others(
    tmp_path: Path,
    two_workers: Any,
    fences: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lab = Lab(tmp_path)
    executor = MeetsItsCallbacks(two_workers, lab.factory, fences)
    # Each revocation waits for its batch's completion to begin releasing its fence (for
    # a batch still measuring, a while): the two meet.
    paused(monkeypatch, "revoke", lambda fence: executor.finishing[fence.path].wait(1.5) or True)
    running = session(lab, executor)
    before = {qid: stored_freq(lab, qid) for qid in ("2",)}
    steps = plan(("fast", ["0"], [measured(0.5, "fast")]), ("slow", ["2"], [measured(3.0, "slow")]))
    watcher = interrupt_once_started(lab, "0", "2")

    with pytest.raises(KeyboardInterrupt):
        running.run(steps, execution_record=execution())
    watcher.join()

    # Every revocation succeeded, the one that met its batch's release included.
    assert "was not revoked" not in caplog.text
    assert_settles_after_interrupt(lab, running, fences, before)


class FailsToRevoke(DaskBatchExecutor):
    """An executor whose first revocation fails."""

    revocations = 0

    @override
    def revoke(self, fence_path: str) -> bool:
        self.revocations += 1
        if self.revocations == 1:
            raise ConnectionError("the fence directory stopped answering")
        return super().revoke(fence_path)


def test_an_interrupt_whose_revocation_fails_still_settles_every_batch(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = FailsToRevoke(two_workers, lab.factory, fences)
    running = session(lab, executor)
    before = {qid: stored_freq(lab, qid) for qid in ("0", "2")}
    steps = plan(("m", ["0", "2"], [measured(2.0)]))
    watcher = interrupt_once_started(lab, "0", "2")

    with pytest.raises(KeyboardInterrupt):
        running.run(steps, execution_record=execution())
    watcher.join()

    assert executor.revocations == 2
    # Both were cancelled: the one whose revocation failed through its fence directly.
    assert_settles_after_interrupt(lab, running, fences, before)


def test_a_batch_in_flight_is_never_sent_again(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(one_worker, lab.factory, fences)
    batch = request(lab, executor, "Measured", run={"delay": 1.0})
    future = executor.submit(batch)

    with pytest.raises(HardwareTaskReplayError, match="already in flight"):
        executor.submit(batch)
    again = execute(executor, batch)

    assert again.error_type == "HardwareTaskReplayError" and not again.started_hardware
    # The first send still owns its fence, open until its batch ended.
    assert batch.fence_path in executor._in_flight and open_fences(fences)
    assert executor.outcome(batch, future).ops[0].success
    assert len(lab.log("start")) == 1
    assert open_fences(fences) == []


class UnreadableWorkers:
    """A worker list that fails as it is read."""

    def __iter__(self) -> Iterator[str]:
        raise OSError("the worker list is unreadable")


def test_a_batch_whose_worker_list_fails_holds_no_fence(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = DaskBatchExecutor(one_worker, lab.factory, fences)

    for _ in range(3):
        batch = request(lab, executor, "Measured")
        with pytest.raises(OSError, match="unreadable"):
            executor.submit(batch, workers=UnreadableWorkers())
        assert open_fences(fences) == [] and not executor._in_flight

    assert not lab.log("start")


# --- Round 7: a worker watched to its end whatever its revocation does ---------------


class NeverRevokes(DaskBatchExecutor):
    """An executor whose every revocation fails."""

    @override
    def revoke(self, fence_path: str) -> bool:
        raise OSError("the fence directory stopped answering")


def wait_until_idle(running: ExecutionSession) -> None:
    """Wait until the session would run again (at most 15 s)."""
    deadline = time.monotonic() + 15.0
    while True:
        try:
            running.ensure_idle()
        except RuntimeError:
            assert time.monotonic() < deadline, "the session never became idle"
            time.sleep(0.01)
        else:
            return


@pytest.mark.usefixtures("shared_clusters")
@pytest.mark.parametrize("failure", ["revocations_raise", "read_only_fence_dir"])
def test_a_worker_whose_revocation_fails_is_watched_until_it_ended(
    tmp_path: Path, fences: str, failure: str
) -> None:
    lab = Lab(tmp_path, {"slow_writes": True})
    remote = NeverRevokes if failure == "revocations_raise" else DaskBatchExecutor
    # No cancel marker can be made in a read-only fence directory.
    read_only = (lambda: Path(fences).chmod(0o500)) if failure == "read_only_fence_dir" else None
    try:
        with persistent_dask_cluster(n_workers=1):
            with dask_client() as client:
                executor = remote(client, lab.factory, fences)
                running = session(lab, executor, max_workers=1)
                watcher = interrupt_when(lab, "write", "store", before=read_only)
                with pytest.raises(KeyboardInterrupt):
                    running.run(
                        plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 4.0})])),
                        execution_record=execution(),
                    )
                watcher.join()
            # The client is closed, so the outcome never comes; the worker still writes.
            wait_until_idle(running)
            # The session went on only once the worker ended: its late write had landed.
            assert stored_freq(lab, "0")[0] == 9.0
            Path(fences).chmod(0o700)
            held = running.store.current(("0", FREQ))
            assert held is not None and held.value == 9.0 and held.invalidated_by is not None
            for resource in sorted(running.quarantined):
                running.release_quarantine(resource)
            with dask_client() as client:
                running.batch_executor = DaskBatchExecutor(client, lab.factory, fences)
                follows = running.run(
                    plan(("a", ["0"], [TaskCall("CheckAmplitude")])),
                    execution_record=execution("2"),
                )
            executor.close()
    finally:
        Path(fences).chmod(0o700)

    # The unverified 9.0 was never measured from.
    assert not follows.ok and running.store.current(("0", "amplitude")) is None
    assert not [event for event in lab.log("run") if event[3] == "CheckAmplitude"]
    assert open_fences(fences) == []


def test_a_session_whose_worker_was_never_seen_to_end_runs_nothing_more(
    tmp_path: Path, fences: str
) -> None:
    lab = Lab(tmp_path)
    running = session(lab, LosesTrack(None, lab.factory, fences), max_workers=1)
    steps = plan(("f", ["0"], [TaskCall("CheckFreq", run={"detuning": 2.0})]))
    assert not running.run(steps, execution_record=execution()).ok

    [batch_id] = running.unconfirmed_batches()
    with pytest.raises(RuntimeError, match="never seen to end"):
        running.ensure_idle()
    with pytest.raises(RuntimeError, match="never seen to end"):
        running.run(steps, execution_record=execution("2"))
    # An operator confirmed it ended.
    running.confirm_worker_finished(batch_id, missing_ok=True)
    running.ensure_idle()


# --- Round 8: a worker never seen to end stops its own run ---------------------------


class LosesSightOfItsWorker(DaskBatchExecutor):
    """An executor whose batches may be cancelled as they measure, after which it cannot
    tell whether their worker still runs them."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.sent: list[Any] = []

    @override
    def submit(self, request: DaskBatchRequest, *, workers: Any = None) -> Any:
        future = super().submit(request, workers=workers)
        self.sent.append(future)
        return future

    @override
    def _running(self, fence_path: str) -> bool:
        raise OSError("the fence can no longer be probed")


def test_a_worker_never_seen_to_end_starts_nothing_more_in_its_run(
    tmp_path: Path, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        FakeModes, "task_mode", lambda _, name: "cr" if name == "MeasuredInCr" else None
    )
    lab = Lab(tmp_path)
    before = stored_freq(lab, "2")
    steps = plan(
        ("a", ["0"], [measured(1.5, "a")]), ("b", ["2"], [TaskCall("MeasuredInCr", call_id="b")])
    )
    assert [op.mode for op in steps.ops] == ["qubit", "cr"]
    with _cluster(2) as cluster, distributed.Client(cluster, set_as_default=False) as client:
        executor = LosesSightOfItsWorker(client, lab.factory, fences)
        running = session(lab, executor, max_workers=1)

        def cancel_once_measuring() -> None:
            eventually(lambda: any(event[3] == "0" for event in lab.log("start")))
            executor.sent[0].cancel()

        canceller = threading.Thread(target=cancel_once_measuring)
        canceller.start()
        summary = running.run(steps, execution_record=execution(), max_concurrency=1)
        canceller.join()
        # Its worker, a process of its own, still measures; the run ended all the same.
        assert not any(event[3] == "0" for event in lab.log("end"))
        eventually(lambda: any(event[3] == "0" for event in lab.log("end")))

    # Qubit 2, in the other mode, never started beside it, nor after it.
    assert not [event for event in lab.log("start") if event[3] == "2"]
    assert stored_freq(lab, "2") == before
    assert not summary.ok and "not started" in summary.errors["b:b@2"]
    [batch_id] = running.unconfirmed_batches()
    assert "OSError" in running.unconfirmed_worker_details()[batch_id][1]
    with pytest.raises(RuntimeError, match="never seen to end"):
        running.ensure_idle()
    assert open_fences(fences) == []


class FindsAWorkerNeverEnded(DaskBatchExecutor):
    """An executor that, as it makes a batch's fence, learns that the worker of another
    batch was never seen to end."""

    session: ExecutionSession | None = None
    submitted = 0

    @override
    def fence_path(self) -> str:
        path = super().fence_path()
        assert self.session is not None
        self.session.holds.hold("elsewhere", "OSError: lost")
        return path

    @override
    def submit(self, request: DaskBatchRequest, *, workers: Any = None) -> Any:
        self.submitted += 1
        return super().submit(request, workers=workers)


def test_a_batch_handed_over_as_a_worker_is_found_never_ended_is_never_sent(
    tmp_path: Path, one_worker: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = FindsAWorkerNeverEnded(one_worker, lab.factory, fences)
    running = session(lab, executor, max_workers=1)
    executor.session = running

    summary = running.run(plan(("m", ["0"], [measured(0.0)])), execution_record=execution())

    assert executor.submitted == 0 and not lab.log("start")
    assert not summary.ok and "not started" in next(iter(summary.errors.values()))
    assert running.unconfirmed_batches() == ("elsewhere",)
    assert open_fences(fences) == []


# --- Round 9: deciding to send a batch and sending it, under one lock ----------------


class SendsWhenTold(DaskBatchExecutor):
    """An executor recording the sites of the batches it sent; with ``pause``, its send
    of qubit 2's batch waits for ``go`` once ``entered`` is set."""

    def __init__(self, *args: Any, pause: bool = False) -> None:
        super().__init__(*args)
        self.pause = pause
        self.sites: list[str] = []
        self.entered, self.go = threading.Event(), threading.Event()
        self.sent_at = 0.0

    @override
    def submit(self, request: DaskBatchRequest, *, workers: Any = None) -> Any:
        if self.pause and request.sites == ("2",):
            self.entered.set()
            self.go.wait(timeout=5.0)
        future = super().submit(request, workers=workers)
        self.sites.extend(request.sites)
        self.sent_at = time.monotonic()
        return future


def test_a_worker_found_never_ended_before_a_batch_is_sent_withholds_it(
    tmp_path: Path, two_workers: Any, fences: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    executor = SendsWhenTold(two_workers, lab.factory, fences)
    running = session(lab, executor)
    before = stored_freq(lab, "2")
    entered, go = threading.Event(), threading.Event()
    admitting = running.admitting

    @contextmanager
    def admitting_when_told(request: DaskBatchRequest) -> Generator[bool]:
        # Qubit 2's batch waits just before the session's lock, as its worker is found
        # never to end.
        if request.sites == ("2",):
            entered.set()
            go.wait(timeout=5.0)
        with admitting(request) as admitted:
            yield admitted

    monkeypatch.setattr(running, "admitting", admitting_when_told)

    def find_a_worker_never_ended() -> None:
        assert entered.wait(timeout=10.0)
        running.holds.hold("elsewhere", "OSError: lost")
        go.set()

    finder = threading.Thread(target=find_a_worker_never_ended)
    finder.start()
    summary = running.run(plan(("m", ["0", "2"], [measured(0.3)])), execution_record=execution())
    finder.join()

    assert "2" not in executor.sites
    assert not [event for event in lab.log("start") if event[3] == "2"]
    assert stored_freq(lab, "2") == before
    assert not summary.ok and "not started" in summary.errors["m:Measured@2"]
    assert open_fences(fences) == []


def test_a_worker_found_never_ended_while_a_batch_is_sent_waits_for_the_send(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    lab = Lab(tmp_path)
    executor = SendsWhenTold(two_workers, lab.factory, fences, pause=True)
    running = session(lab, executor)
    found: dict[str, Any] = {}

    def find_a_worker_never_ended() -> None:
        assert executor.entered.wait(timeout=10.0)
        holding = threading.Thread(target=lambda: running.holds.hold("elsewhere", "OSError: lost"))
        holding.start()
        time.sleep(0.3)
        # Qubit 2's batch is being sent: the worker is recorded only once it was.
        found["waited"] = holding.is_alive()
        executor.go.set()
        holding.join()
        found["at"] = time.monotonic()

    finder = threading.Thread(target=find_a_worker_never_ended)
    finder.start()
    running.run(plan(("m", ["0", "2"], [measured(0.3)])), execution_record=execution())
    finder.join()

    assert found["waited"] and executor.sent_at <= found["at"]
    assert "2" in executor.sites
    assert running.unconfirmed_batches() == ("elsewhere",)
    assert open_fences(fences) == []


MUXES = MuxMapping.from_groups({0: ["0", "1"], 1: ["2", "3"]})


def scan_plan() -> CalibrationPlan:
    qids = ("0", "1", "2", "3")
    representatives = MUXES.representatives_of(qids)
    step = StepPlanInput("scan", qids, (TaskCall("MuxScan"),), representatives=representatives)
    return plan_from_steps([step], REGISTRY, backend=FakeBackend())


def test_a_mux_level_call_ends_alike_in_this_process_and_on_dask_workers(
    tmp_path: Path, two_workers: Any, fences: str
) -> None:
    def run(name: str, remote: bool) -> tuple[Any, ...]:
        (tmp_path / name).mkdir()
        lab = Lab(tmp_path / name)
        executor = DaskBatchExecutor(two_workers, lab.factory, fences) if remote else None
        running = session(lab, executor, mux_mapping=MUXES)
        summary = running.run(scan_plan(), execution_record=execution())
        ops = sorted((op.site, op.status, op.delegated) for op in summary.op_results)
        held = {
            qid: found.value
            for qid in ("0", "1", "2", "3")
            if (found := running.store.current((qid, READOUT))) is not None
        }
        stored = {
            qid: read[READOUT]["value"]
            for qid in held
            if (read := lab.store.read_parameters(CalibrationTarget(PROJECT, CHIP, qid, "qubit")))
        }
        if remote:
            assert sorted(event[4] for event in lab.log("run")) == ["0", "2"]
        return ops, held, stored

    here, there = run("here", remote=False), run("there", remote=True)

    assert here == there
    ops, _, stored = there
    assert ops == [(qid, "succeeded", qid in ("1", "3")) for qid in ("0", "1", "2", "3")]
    assert stored == {"0": 7.0, "1": 7.1, "2": 7.2, "3": 7.3}


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize("twice", ["target", "op", "member_op", "member_of_both"])
def test_a_request_that_plans_an_op_or_a_target_twice_is_refused(
    tmp_path: Path, fences: str, twice: str
) -> None:
    lab = Lab(tmp_path)
    planned = {op.sites[0]: PlannedOp.of(op) for op in scan_plan().ops}
    first, share, other = planned["0"], planned["1"], planned["2"]
    ops, members, refusal = {
        "target": ((first, replace(first, op_id="again")), {}, r"target planned twice: \['0'\]"),
        "op": ((first, replace(other, op_id=first.op_id)), {}, "op planned twice"),
        "member_op": (
            (first, other),
            {"0": (replace(share, op_id=other.op_id),)},
            "op planned twice",
        ),
        "member_of_both": (
            (first, other),
            {"0": (share,), "2": (replace(share, op_id="again", measured_by=other.op_id),)},
            r"target planned twice: \['1'\]",
        ),
    }[twice]
    batch = replace(
        request(lab, None, "Measured", fences=fences),
        task_name="MuxScan",
        sites=tuple(op.sites[0] for op in ops),
        op_ids=tuple(op.op_id for op in ops),
        planned=ops,
        members=members,
        mux_mapping=MuxMappingSnapshot.of(MUXES),
    )

    refused = dask_executor.execute_dask_batch(batch)

    assert refused.error_type == "ValueError" and not refused.ambiguous
    assert re.search(refusal, refused.error_message)
    assert lab.log("run") == [] and lab.log("connect") == []


@pytest.mark.usefixtures("in_process")
@pytest.mark.parametrize(
    "mismatch",
    [
        "source",
        "sites",
        "update_params",
        "other_mux",
        "itself",
        "twice",
        "other_call",
        "measured_by",
        "representative",
        "no_mapping",
    ],
)
def test_a_request_whose_members_are_not_its_plan_s_is_refused(
    tmp_path: Path, fences: str, mismatch: str
) -> None:
    lab = Lab(tmp_path)
    planned = {op.sites[0]: PlannedOp.of(op) for op in scan_plan().ops}
    representative, share = planned["0"], planned["1"]
    members = {
        "source": {"2": (share,)},
        "sites": {"0": (replace(share, sites=("1", "3")),)},
        "update_params": {"0": (replace(share, update_params=False),)},
        "other_mux": {"0": (replace(planned["3"], measured_by=representative.op_id),)},
        "itself": {"0": (replace(planned["0"], measured_by=representative.op_id),)},
        "twice": {"0": (share, replace(share, op_id="again"))},
        "other_call": {"0": (replace(share, call_id="other"),)},
        "measured_by": {"0": (replace(share, measured_by="scan:MuxScan@2"),)},
    }.get(mismatch, {"0": (share,)})
    muxes = MuxMapping.from_groups({0: ["1", "0"]}) if mismatch == "representative" else MUXES
    batch = replace(
        request(lab, None, "Measured", fences=fences),
        task_name="MuxScan",
        op_ids=(representative.op_id,),
        planned=(representative,),
        members=members,
        mux_mapping=None if mismatch == "no_mapping" else MuxMappingSnapshot.of(muxes),
    )

    refused = dask_executor.execute_dask_batch(batch)

    assert refused.error_type == "ValueError" and not refused.ambiguous
    assert lab.log("run") == [] and lab.log("connect") == []
