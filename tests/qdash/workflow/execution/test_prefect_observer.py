"""Each V2 batch the driver runs is one Prefect task run inside a flow run, and none outside.

The unit tests replace Prefect with recording stand-ins (``tests/conftest.py`` mocks it for
the whole suite). The last test runs :mod:`.prefect_observation_check` in a process of its
own, against a temporary Prefect server, with batches on driver threads and on a Dask
``LocalCluster`` of two worker processes, and reads the task runs back from Prefect's API.
"""

from __future__ import annotations

import contextvars
import json
import os
import subprocess
import sys
import threading
import types
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.workflow.execution import prefect_observer
from qdash.workflow.execution.prefect_observer import BatchObserver, BatchTelemetry, batch_run_name
from qdash.workflow.execution.session import (
    RemoteBatchError,
    RunSummary,
    WorkerRun,
    _Done,
    batch_telemetry,
)
from qdash.workflow.execution.task.types import TaskExecutionResult
from qdash.workflow.execution.worker_pool import WorkerPool

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[4]

# The module-scoped Prefect report is made once, on one worker.
pytestmark = pytest.mark.xdist_group("prefect_observer")


@pytest.mark.parametrize(
    ("targets", "name"),
    [
        (["0"], "CheckRabi[0]"),
        (["0", "4", "8", "12"], "CheckRabi[0,4,8,12]"),
        ([str(q) for q in range(0, 64, 4)], "CheckRabi[0,4,8,+13]"),
        (["0-1", "8-9"], "CheckRabi[0-1,8-9]"),
    ],
)
def test_a_task_run_names_its_task_and_targets(targets: list[str], name: str) -> None:
    assert batch_run_name("CheckRabi", targets) == name


def test_outside_a_flow_run_a_batch_runs_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_prefect() -> Any:
        raise AssertionError("no Prefect task outside a flow run")

    monkeypatch.setattr(prefect_observer, "_batch_task", no_prefect)
    observer = BatchObserver()

    found = observer.run(
        batch_id="b1",
        task_name="CheckRabi",
        targets=["0"],
        run=lambda: "measured",
        report=lambda _: BatchTelemetry("succeeded"),
    )

    assert not observer.enabled
    assert found == "measured"
    assert (observer.peak_active, observer.task_runs, observer.active) == (1, 0, 0)


def test_a_stand_in_for_prefect_s_flow_run_context_is_no_flow_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As the emulator end-to-end tests fake it: a flow run context without Prefect.
    run_context = types.SimpleNamespace(flow_run=types.SimpleNamespace(id="flow-1"))
    context = types.SimpleNamespace(FlowRunContext=types.SimpleNamespace(get=lambda: run_context))
    monkeypatch.setitem(sys.modules, "prefect.context", context)

    assert not prefect_observer.flow_run_active()
    assert not BatchObserver().enabled


def test_the_observer_counts_the_batches_executing_at_once() -> None:
    observer = BatchObserver(enabled=False)
    together, leaving = threading.Barrier(3), threading.Barrier(3)

    def run() -> int:
        together.wait(timeout=5)
        seen = observer.active
        leaving.wait(timeout=5)
        return seen

    pool: WorkerPool[int] = WorkerPool(3)
    futures = [
        pool.submit(
            lambda: observer.run(
                batch_id="b",
                task_name="T",
                targets=["0"],
                run=run,
                report=lambda _: BatchTelemetry("succeeded"),
            )
        )
        for _ in range(3)
    ]
    pool.shutdown()

    assert [future.result() for future in futures] == [3, 3, 3]
    assert observer.peak_active == 3 and observer.active == 0


def test_a_worker_thread_runs_in_the_submitting_thread_s_context() -> None:
    flow_run: contextvars.ContextVar[str | None] = contextvars.ContextVar("flow_run", default=None)
    flow_run.set("flow-1")
    pool: WorkerPool[str | None] = WorkerPool(2)

    future = pool.submit(flow_run.get)
    pool.shutdown()

    assert future.result() == "flow-1"


class _Logger:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, dict[str, Any]]] = []

    def _log(self, level: str, message: str, extra: dict[str, Any]) -> None:
        self.lines.append((level, message, extra["workflow_batch"]))

    def info(self, message: str, *, extra: dict[str, Any]) -> None:
        self._log("info", message, extra)

    def warning(self, message: str, *, extra: dict[str, Any]) -> None:
        self._log("warning", message, extra)

    def error(self, message: str, *, extra: dict[str, Any]) -> None:
        self._log("error", message, extra)

    def exception(self, message: str, *, extra: dict[str, Any]) -> None:
        self._log("exception", message, extra)


class _Task:
    """Prefect's task, as far as the observer uses it: each call is one task run, whose
    final state is what its body returns, or ``Failed`` when the body raised."""

    def __init__(self, runs: list[dict[str, Any]], options: dict[str, Any] | None = None) -> None:
        self.runs, self.options = runs, options or {}

    def with_options(self, **options: Any) -> _Task:
        return _Task(self.runs, options)

    def __call__(self, batch: Any, *, return_state: bool) -> Any:
        assert return_state
        run: dict[str, Any] = {**self.options, "thread": threading.current_thread().name}
        self.runs.append(run)
        try:
            run["state"] = prefect_observer._run_observed(batch)
        except Exception as err:
            run["state"] = ("Failed", repr(err))
        return run["state"]


@pytest.fixture
def prefect(monkeypatch: pytest.MonkeyPatch) -> tuple[list[dict[str, Any]], _Logger]:
    """Stand-ins for the Prefect task, run logger and states a batch's task run uses."""
    runs: list[dict[str, Any]] = []
    run_logger = _Logger()
    module = types.ModuleType("prefect")
    module.get_run_logger = lambda: run_logger  # ty: ignore[missing-attribute]
    states = types.ModuleType("prefect.states")
    for name in ("Completed", "Failed", "Cancelled"):
        setattr(states, name, lambda message, name=name: (name, message))
    monkeypatch.setitem(sys.modules, "prefect", module)
    monkeypatch.setitem(sys.modules, "prefect.states", states)
    monkeypatch.setattr(prefect_observer, "_batch_task", lambda: _Task(runs))
    return runs, run_logger


def observe(
    observer: BatchObserver, telemetry: BatchTelemetry, run: Callable[[], str] | None = None
) -> str:
    return observer.run(
        batch_id="b7",
        task_name="CheckRabi",
        targets=["0", "4"],
        run=run or (lambda: "result"),
        report=lambda result: telemetry,
    )


@pytest.mark.parametrize(
    ("outcome", "state", "level"),
    [
        ("succeeded", "Completed", "info"),
        ("partial", "Completed", "info"),
        ("not_run", "Completed", "info"),
        ("failed", "Failed", "error"),
        ("cancelled", "Cancelled", "warning"),
    ],
)
def test_in_a_flow_run_each_batch_is_one_task_run_ending_as_it_did(
    prefect: tuple[list[dict[str, Any]], _Logger], outcome: Any, state: str, level: str
) -> None:
    runs, run_logger = prefect
    observer = BatchObserver(enabled=True)
    telemetry = BatchTelemetry(
        outcome, worker_id="Worker-1", worker_pid=4242, session_recreated=True, message="why"
    )

    assert observe(observer, telemetry) == "result"

    [run] = runs
    assert run["name"] == "CheckRabi"
    assert run["task_run_name"] == "CheckRabi[0,4]"
    assert run["state"] == (state, "why")
    (_, started, start), (ended_level, ended, end) = run_logger.lines
    assert started.startswith("Workflow batch started: batch_id=b7")
    assert start == {
        "batch_id": "b7",
        "task_name": "CheckRabi",
        "targets": ["0", "4"],
        "active_concurrency": 1,
    }
    assert ended_level == level and f"outcome={outcome}" in ended
    assert {k: end[k] for k in ("worker_id", "worker_pid", "session_recreated", "outcome")} == {
        "worker_id": "Worker-1",
        "worker_pid": 4242,
        "session_recreated": True,
        "outcome": outcome,
    }
    assert end["active_concurrency"] == 1 and end["elapsed_s"] >= 0
    assert observer.task_runs == 1


def test_a_batch_that_raises_fails_its_task_run_and_raises_to_the_driver(
    prefect: tuple[list[dict[str, Any]], _Logger],
) -> None:
    runs, run_logger = prefect
    observer = BatchObserver(enabled=True)
    error = RuntimeError("controller fault")

    def raising() -> str:
        raise error

    with pytest.raises(RuntimeError) as raised:
        observe(observer, BatchTelemetry("succeeded"), raising)

    assert raised.value is error
    assert runs[0]["state"][0] == "Failed"
    assert run_logger.lines[-1][0] == "exception"
    assert run_logger.lines[-1][2]["outcome"] == "raised"
    assert observer.active == 0


@pytest.mark.parametrize("failing", [1, 2], ids=["start-log", "end-log"])
def test_a_log_that_fails_neither_loses_nor_repeats_the_measurement(
    prefect: tuple[list[dict[str, Any]], _Logger],
    monkeypatch: pytest.MonkeyPatch,
    failing: int,
) -> None:
    runs, run_logger = prefect
    written = run_logger.info
    calls: list[str] = []

    def info(message: str, *, extra: dict[str, Any]) -> None:
        calls.append(message)
        if len(calls) == failing:
            raise OSError("the log disk is full")
        written(message, extra=extra)

    monkeypatch.setattr(run_logger, "info", info)
    observer = BatchObserver(enabled=True)
    measured: list[int] = []

    def measure() -> str:
        measured.append(1)
        return "result"

    found = observe(observer, BatchTelemetry("succeeded"), measure)

    assert (found, measured) == ("result", [1])
    # Observation failed, the batch did not: its task run still ends as the batch did.
    assert [run["state"] for run in runs] == [("Completed", "succeeded")]
    assert observer.task_runs == 1 and observer.active == 0


def test_a_run_logger_that_cannot_be_had_never_stops_the_batch(
    prefect: tuple[list[dict[str, Any]], _Logger], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, _ = prefect

    def unavailable() -> Any:
        raise RuntimeError("no run context")

    monkeypatch.setattr(sys.modules["prefect"], "get_run_logger", unavailable)
    measured: list[int] = []

    def measure() -> str:
        measured.append(1)
        return "result"

    found = observe(BatchObserver(enabled=True), BatchTelemetry("succeeded"), measure)

    assert (found, measured) == ("result", [1])
    assert [run["state"] for run in runs] == [("Completed", "succeeded")]


def test_a_batch_runs_all_the_same_when_prefect_fails_before_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Unreachable:
        def with_options(self, **options: Any) -> Any:
            def call(batch: Any, *, return_state: bool) -> Any:
                raise ConnectionError("the Prefect API is unreachable")

            return call

    monkeypatch.setattr(prefect_observer, "_batch_task", Unreachable)
    observer = BatchObserver(enabled=True)
    ran: list[str] = []

    found = observe(observer, BatchTelemetry("succeeded"), lambda: ran.append("x") or "result")

    assert (found, ran, observer.task_runs) == ("result", ["x"], 0)


def done(**fields: Any) -> _Done:
    # The telemetry reads only the outcome's own fields, never its job.
    return _Done(cast("Any", None), worker_id="t", worker_pid=7, **fields)


def result(qid: str, *, success: bool) -> TaskExecutionResult:
    return TaskExecutionResult(
        task_name="CheckRabi", task_type="qubit", qid=qid, success=success, message=""
    )


@pytest.mark.parametrize(
    ("fields", "outcome", "message"),
    [
        ({"results": {"0": result("0", success=True)}}, "succeeded", "1 succeeded"),
        (
            {"results": {"0": result("0", success=True), "4": result("4", success=False)}},
            "partial",
            "1 succeeded, failed: ['4']",
        ),
        (
            {"results": {"0": result("0", success=False), "4": result("4", success=False)}},
            "failed",
            "every op failed: ['0', '4']",
        ),
        (
            {"error": RemoteBatchError("worker died", ambiguous=True)},
            "failed",
            "RemoteBatchError: worker died",
        ),
        ({"cancelled": True}, "cancelled", "not started: the run was interrupted"),
        # Refused by the gate before the hardware: V1 reports the refusal as an error.
        (
            {"cancelled": True, "error": RuntimeError("run cancelled")},
            "cancelled",
            "not started: the run was interrupted",
        ),
        (
            {"expired": True, "error": RuntimeError("inputs expired before measurement")},
            "not_run",
            "not run: an input would expire before measurement",
        ),
        # Stopped while it measured: the device state is unknown, the batch failed.
        (
            {"cancelled": True, "started_hardware": True, "error": RuntimeError("stopped")},
            "failed",
            "RuntimeError: stopped",
        ),
        ({"stale": True}, "not_run", "not run: its inputs changed"),
        ({"expired": True}, "not_run", "not run: an input would expire before measurement"),
    ],
)
def test_a_batch_s_outcome_decides_its_task_run_state(
    fields: dict[str, Any], outcome: str, message: str
) -> None:
    telemetry = batch_telemetry(done(**fields))

    assert (telemetry.outcome, telemetry.message) == (outcome, message)
    assert (telemetry.worker_id, telemetry.worker_pid) == ("t", 7)


def test_a_run_summary_keeps_a_compact_runtime_note() -> None:
    summary = RunSummary(
        status_counts={"succeeded": 3, "failed": 1},
        failed_ops=("op4",),
        errors={},
        quarantined_resources=(),
        batches_executed=4,
        peak_concurrency=2,
        sessions_recreated=1,
        worker_runs=(
            WorkerRun("b1", ("op1",), 101, True, "Worker-a"),
            WorkerRun("b2", ("op2",), 102, False, "Worker-b"),
            WorkerRun("b3", ("op3",), 101, False, "Worker-a"),
            WorkerRun("b4", ("op4",), -1, False, None),
        ),
        peak_active=2,
        task_runs=4,
    )

    note = summary.runtime_note()

    assert note == {
        "batches_executed": 4,
        "peak_concurrency": 2,
        "peak_active": 2,
        "sessions_recreated": 1,
        "worker_pids": [101, 102],
        "worker_ids": ["Worker-a", "Worker-b"],
        "task_runs": 4,
        "status_counts": {"succeeded": 3, "failed": 1},
        "excluded_ops": 0,
        "quarantined_resources": [],
    }
    assert json.loads(json.dumps(note)) == note


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    start = max(datetime.fromisoformat(a["start_time"]), datetime.fromisoformat(b["start_time"]))
    end = min(datetime.fromisoformat(a["end_time"]), datetime.fromisoformat(b["end_time"]))
    return start < end


@pytest.fixture(scope="module")
def prefect_report() -> dict[str, Any]:
    pytest.importorskip("distributed")
    found = subprocess.run(
        [sys.executable, "-m", "tests.qdash.workflow.execution.prefect_observation_check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        env={k: v for k, v in os.environ.items() if k != "PREFECT_API_URL"},
    )
    assert found.returncode == 0, found.stderr[-4000:]
    return json.loads(found.stdout)


@pytest.mark.parametrize("mode", ["threads", "dask"])
def test_prefect_records_one_task_run_per_batch_run_in_parallel(
    prefect_report: dict[str, Any], mode: str
) -> None:
    report = prefect_report[mode]
    summary, runs = report["summary"], report["task_runs"]
    by_name = {run["name"]: run for run in runs}

    # One task run per batch the driver ran: no op of its own, no extra run.
    assert len(runs) == summary["task_runs"] == summary["batches_executed"] == 4
    assert sorted(by_name) == ["CheckAmplitude[0,2]", "Measured[0]", "Measured[2]", "Measured[3]"]
    assert {name: run["state"] for name, run in by_name.items()} == {
        "CheckAmplitude[0,2]": "COMPLETED",
        "Measured[0]": "COMPLETED",
        "Measured[2]": "COMPLETED",
        "Measured[3]": "FAILED",
    }
    assert by_name["Measured[3]"]["outcome"] == "failed"
    # The two one-second measurements ran at once, each on a worker of its own.
    first, second = by_name["Measured[0]"], by_name["Measured[2]"]
    assert _overlap(first, second)
    assert first["worker_id"] != second["worker_id"]
    assert summary["peak_active"] == 2
    assert "2" in {first["active_concurrency"], second["active_concurrency"]}
    pids = {run["worker_pid"] for run in (first, second)}
    if mode == "dask":
        assert len(pids) == 2
        assert sorted(summary["worker_pids"]) == sorted(int(pid) for pid in pids)
        assert {first["worker_id"], second["worker_id"]} == set(summary["worker_ids"])
    else:
        assert len(pids) == 1
        assert summary["worker_ids"] == []
