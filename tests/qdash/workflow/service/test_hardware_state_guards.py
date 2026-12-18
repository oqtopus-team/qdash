"""Errors that leave the hardware state unknown stop the run instead of failing one call."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service._internal import dask_runner, scheduling_tasks
from qdash.workflow.service._internal.call_runner import (
    _ends_run,
    aborts_batch_retry,
    run_target_calls,
)

if TYPE_CHECKING:
    from qdash.workflow.service._internal.runtime import ExecutionRuntime


class HardwareStateUnknown(RuntimeError):
    """Stands in for a plugin's fatal error; core sees only the attribute."""

    abort_batch_retry = True


class CancelledRun(Exception):
    """Named like Prefect's; core matches cancellation by class name."""


class RecordingLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def _record(self, message: str, *args: object) -> None:
        self.messages.append(message % args)

    error = info = warning = exception = _record


def _plan(*names: str) -> StepCalls:
    calls = normalize_calls(TaskCall(name=name) for name in names)
    return StepCalls(step_id="step", calls=calls, continue_on_failure=True)


@pytest.mark.parametrize(
    "error",
    [
        ExceptionGroup("batch", [HardwareStateUnknown("port")]),
        ExceptionGroup(
            "outer", [ValueError("x"), ExceptionGroup("inner", [HardwareStateUnknown()])]
        ),
        RuntimeError("wrapped"),
    ],
    ids=["group", "nested-group", "cause-of-group"],
)
def test_abort_is_found_in_exception_groups(error: Exception) -> None:
    if not isinstance(error, ExceptionGroup):
        error.__cause__ = ExceptionGroup("batch", [HardwareStateUnknown()])

    assert aborts_batch_retry(error)


def test_a_group_of_ordinary_errors_does_not_abort() -> None:
    assert not aborts_batch_retry(ExceptionGroup("batch", [ValueError("a"), KeyError("b")]))


def test_a_self_referencing_chain_terminates() -> None:
    error = RuntimeError("loop")
    error.__context__ = error

    assert not aborts_batch_retry(error)


def test_a_cancellation_inside_a_nested_group_ends_the_run() -> None:
    error = ExceptionGroup("outer", [ExceptionGroup("inner", [CancelledRun("stop")])])

    assert _ends_run(error)
    assert not _ends_run(ExceptionGroup("outer", [ValueError("x")]))


class _AbortingSession:
    backend_name = "qubex"

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls: list[str] = []

    def execute_task(self, task_name: str, qid: str, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(task_name)
        if task_name == "breaks":
            raise self.error
        return {"task_id": f"{task_name}-{qid}"}


@pytest.mark.parametrize(
    "error",
    [HardwareStateUnknown("unknown"), ExceptionGroup("g", [HardwareStateUnknown("unknown")])],
    ids=["plain", "group"],
)
def test_a_single_target_call_raises_a_hardware_state_error_even_when_best_effort(
    error: Exception,
) -> None:
    session = _AbortingSession(error)
    logger = RecordingLogger()

    with pytest.raises(type(error)):
        run_target_calls(
            cast("ExecutionRuntime", session), "0", _plan("first", "breaks", "last"), logger
        )

    assert session.calls == ["first", "breaks"]
    assert any("hardware state unknown" in message for message in logger.messages)


def test_an_ordinary_single_target_failure_is_still_recorded() -> None:
    session = _AbortingSession(ValueError("fit failed"))

    result = run_target_calls(
        cast("ExecutionRuntime", session), "0", _plan("first", "breaks", "last"), RecordingLogger()
    )

    assert [call["status"] for call in result["calls"]] == ["success", "failed", "success"]


class _RaisingFuture:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def result(self) -> Any:
        raise self.error


def test_a_chunk_whose_hardware_state_is_unknown_stops_the_stage() -> None:
    error = RuntimeError("task failed")
    error.__cause__ = HardwareStateUnknown("port unit0:tx_p02")

    with pytest.raises(RuntimeError) as raised:
        scheduling_tasks._chunk_result(
            RecordingLogger(), [["0", "1"]], _RaisingFuture(error), _plan("a")
        )

    assert raised.value is error


def test_an_ordinary_chunk_failure_still_fails_only_its_qubits() -> None:
    results = scheduling_tasks._chunk_result(
        RecordingLogger(), [["0", "1"]], _RaisingFuture(RuntimeError("worker died")), _plan("a")
    )

    assert set(results) == {"0", "1"}
    assert all(result["status"] == "failed" for result in results.values())


def test_the_execution_fence_refuses_a_second_start(tmp_path: Path) -> None:
    fence = str(tmp_path / "task-0")

    scheduling_tasks._claim_execution_fence(fence)
    with pytest.raises(scheduling_tasks.HardwareTaskReplayError, match="task-0"):
        scheduling_tasks._claim_execution_fence(fence)
    scheduling_tasks._claim_execution_fence(None)


@pytest.mark.parametrize("task_name", ["calibrate_mux_chunk", "calibrate_mux_qubits"])
def test_a_replayed_hardware_task_fails_before_touching_the_hardware(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, task_name: str
) -> None:
    sessions: list[list[str]] = []

    def run_in_session(_worker: Any, qids: list[str], _body: Any) -> dict[str, Any]:
        sessions.append(qids)
        return {}

    monkeypatch.setattr(scheduling_tasks, "_run_in_task_session", run_in_session)
    task = getattr(scheduling_tasks, task_name)
    args: dict[str, Any] = (
        {"mux_groups": [["0", "1"]]} if task_name == "calibrate_mux_chunk" else {"qids": ["0", "1"]}
    )
    fence = str(tmp_path / "task-0")

    task(**args, plan=_plan("a"), worker=None, fence_path=fence)
    with pytest.raises(scheduling_tasks.HardwareTaskReplayError):
        task(**args, plan=_plan("a"), worker=None, fence_path=fence)
    # Without a fence, direct callers keep running as before.
    task(**args, plan=_plan("a"), worker=None)

    assert sessions == [["0", "1"], ["0", "1"]]


def test_the_fence_directory_is_removed_after_the_flow() -> None:
    with scheduling_tasks._execution_fences(2) as fences:
        directory = Path(fences[0]).parent
        assert directory.is_dir()
        assert len(set(fences)) == 2
        scheduling_tasks._claim_execution_fence(fences[0])

    assert not directory.exists()


def _crash_on_every_run(attempts_file: str) -> Any:
    # Defined in a closure so the worker unpickles it by value, not by module path.
    def crash() -> None:
        import os

        with open(attempts_file, "a", encoding="utf-8") as attempts:  # noqa: PTH123
            attempts.write("x")
        os._exit(1)

    return crash


def test_a_dask_worker_that_dies_mid_task_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    distributed = pytest.importorskip("distributed")
    captured: dict[str, Any] = {}

    def capture(*, cluster_kwargs: dict[str, Any]) -> object:
        captured.update(cluster_kwargs)
        return object()

    monkeypatch.setattr(dask_runner, "_DASK_AVAILABLE", True)
    monkeypatch.setattr(dask_runner, "DaskTaskRunner", capture, raising=False)
    dask_runner.get_dask_task_runner(1)
    attempts = tmp_path / "attempts"

    with (
        distributed.LocalCluster(**captured, dashboard_address=None) as cluster,
        distributed.Client(cluster) as client,
    ):
        future = client.submit(_crash_on_every_run(str(attempts)), pure=False)
        with pytest.raises(distributed.KilledWorker):
            future.result(timeout=120)

    # One start only: the restarted worker never received the task again.
    assert attempts.read_text(encoding="utf-8") == "x"
