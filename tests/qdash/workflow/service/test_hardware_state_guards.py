"""Errors that leave the hardware state unknown stop the run instead of failing one call."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.execution import dask_cluster as dask_runner
from qdash.workflow.execution.barriers import parallel_tasks
from qdash.workflow.execution.barriers.call_runner import run_target_calls
from qdash.workflow.execution.task.errors import aborts_batch_retry, is_run_ending

if TYPE_CHECKING:
    from qdash.workflow.service.runtime import CalibrationRuntime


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

    assert is_run_ending(error)
    assert not is_run_ending(ExceptionGroup("outer", [ValueError("x")]))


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
            cast("CalibrationRuntime", session), "0", _plan("first", "breaks", "last"), logger
        )

    assert session.calls == ["first", "breaks"]
    assert any("hardware state unknown" in message for message in logger.messages)


def test_an_ordinary_single_target_failure_is_still_recorded() -> None:
    session = _AbortingSession(ValueError("fit failed"))

    result = run_target_calls(
        cast("CalibrationRuntime", session),
        "0",
        _plan("first", "breaks", "last"),
        RecordingLogger(),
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
        parallel_tasks._chunk_result(
            RecordingLogger(), [["0", "1"]], _RaisingFuture(error), _plan("a")
        )

    assert raised.value is error


def test_an_ordinary_chunk_failure_still_fails_only_its_qubits() -> None:
    results = parallel_tasks._chunk_result(
        RecordingLogger(), [["0", "1"]], _RaisingFuture(RuntimeError("worker died")), _plan("a")
    )

    assert set(results) == {"0", "1"}
    assert all(result["status"] == "failed" for result in results.values())


class FakeKilledWorkerError(Exception):
    """Stand-in for ``distributed.KilledWorker``, which core matches by class name."""


FakeKilledWorkerError.__name__ = "KilledWorker"


@pytest.mark.parametrize(
    "wrap",
    [
        lambda error: error,
        lambda error: ExceptionGroup("chunk", [error]),
        lambda error: _caused(RuntimeError("prefect task failed"), error),
    ],
    ids=["direct", "group", "cause"],
)
def test_a_lost_dask_worker_stops_the_stage(wrap: Any) -> None:
    error = wrap(FakeKilledWorkerError("worker died running calibrate_mux_chunk"))

    with pytest.raises(type(error)) as raised:
        parallel_tasks._chunk_result(
            RecordingLogger(), [["0", "1"]], _RaisingFuture(error), _plan("a")
        )

    assert raised.value is error


def test_a_replayed_hardware_task_stops_the_stage() -> None:
    error = parallel_tasks.HardwareTaskReplayError("started twice")

    assert aborts_batch_retry(error)
    with pytest.raises(parallel_tasks.HardwareTaskReplayError):
        parallel_tasks._chunk_result(RecordingLogger(), [["0"]], _RaisingFuture(error), _plan("a"))


def _caused(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


def test_the_execution_fence_refuses_a_second_start(tmp_path: Path) -> None:
    fence = str(tmp_path / "task-0")

    parallel_tasks._claim_execution_fence(fence)
    with pytest.raises(parallel_tasks.HardwareTaskReplayError, match="task-0"):
        parallel_tasks._claim_execution_fence(fence)
    parallel_tasks._claim_execution_fence(None)


@pytest.mark.parametrize("task_name", ["calibrate_mux_chunk", "calibrate_mux_qubits"])
def test_a_replayed_hardware_task_fails_before_touching_the_hardware(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, task_name: str
) -> None:
    sessions: list[list[str]] = []

    def run_in_session(
        _worker: Any, qids: list[str], _body: Any, _open_session: Any
    ) -> dict[str, Any]:
        sessions.append(qids)
        return {}

    monkeypatch.setattr(parallel_tasks, "_run_in_task_session", run_in_session)
    task = getattr(parallel_tasks, task_name)
    args: dict[str, Any] = (
        {"mux_groups": [["0", "1"]]} if task_name == "calibrate_mux_chunk" else {"qids": ["0", "1"]}
    )
    fence = str(tmp_path / "task-0")

    task(**args, plan=_plan("a"), worker=None, open_session=None, fence_path=fence)
    with pytest.raises(parallel_tasks.HardwareTaskReplayError):
        task(**args, plan=_plan("a"), worker=None, open_session=None, fence_path=fence)
    # Without a fence, direct callers keep running as before.
    task(**args, plan=_plan("a"), worker=None, open_session=None)

    assert sessions == [["0", "1"], ["0", "1"]]


def test_the_fence_directory_is_removed_after_the_flow() -> None:
    with parallel_tasks._execution_fences(2) as fences:
        directory = Path(fences[0]).parent
        assert directory.is_dir()
        assert len(set(fences)) == 2
        parallel_tasks._claim_execution_fence(fences[0])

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
    monkeypatch.setattr(dask_runner, "_isolated_runner_class", lambda: capture)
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


def test_a_batch_whose_results_cannot_be_saved_is_never_measured_again() -> None:
    from types import SimpleNamespace

    from qdash.workflow.execution import prefect_tasks

    measured: list[list[str]] = []

    def execute_batch(**kwargs: Any) -> tuple[object, dict[str, Any]]:
        measured.append(list(kwargs["qids"]))
        return kwargs["execution_record"], {}

    def save() -> None:
        raise OSError("database unavailable")

    context = SimpleNamespace(
        id="ctx", runner=SimpleNamespace(execute_batch=execute_batch), save=save
    )
    task = SimpleNamespace(get_name=lambda: "CheckResonatorSpectroscopy")

    with pytest.raises(
        prefect_tasks.TaskPersistenceError, match="saving its results failed"
    ) as raised:
        prefect_tasks.run_task_batch(
            cast("Any", None),
            cast("Any", object()),
            cast("Any", context),
            cast("Any", task),
            ["36", "40"],
        )

    assert measured == [["36", "40"]]
    # The call runner sees an error that forbids retrying the batch MUX by MUX.
    wrapped = RuntimeError("batch call failed")
    wrapped.__cause__ = raised.value
    assert aborts_batch_retry(wrapped)


def _history_failing_task_runner(saved: list[str], fail_on: str) -> Any:
    """A ``TaskRunner`` whose terminal history write fails for ``fail_on``."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from pymongo.errors import AutoReconnect

    from qdash.workflow.execution.task.outcomes import TaskOutcomeRecorder
    from qdash.workflow.execution.task.runner import TaskRunner

    def save(task: Any, _model: Any) -> None:
        saved.append(task.qid)
        if task.qid == fail_on:
            raise AutoReconnect("transient disconnect on the terminal history write")

    state = MagicMock()
    state.get_task.side_effect = lambda _name, _kind, qid: SimpleNamespace(
        qid=qid, quality_metrics={}
    )
    events = MagicMock()
    events.require_task_allowed.return_value = SimpleNamespace(overrides={})
    task_runner: Any = object.__new__(TaskRunner)
    task_runner.state = state
    task_runner._events = events
    task_runner._outcomes = TaskOutcomeRecorder(
        state, cast("Any", SimpleNamespace(record_task_result=save)), events
    )
    task_runner._outcomes.record_failure = MagicMock()
    task_runner._outcomes.record_task_start = MagicMock()
    task_runner._start_task = MagicMock()
    task_runner._require_mux_mapping = MagicMock()
    task_runner._progress_context = lambda *_args: nullcontext()
    task_runner._parameter_resolver = MagicMock()
    task_runner._save_run_raw_data = MagicMock()
    task_runner._completer = MagicMock()
    task_runner._update_execution = lambda record: record
    return task_runner


def test_a_terminal_history_failure_after_the_batch_measured_is_not_retried() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from typing_extensions import override

    from qdash.plugin_sdk import BatchRunner, RunResult
    from qdash.workflow.execution.task.types import TaskPersistenceError

    measured: list[list[str]] = []
    saved: list[str] = []

    class _MeasuringRunner(BatchRunner):
        @override
        def run(self, backend: Any, qids: list[str]) -> RunResult:
            measured.append(list(qids))
            return RunResult(raw_result=None)

    task_runner = _history_failing_task_runner(saved, fail_on="36")
    task = SimpleNamespace(
        get_name=lambda: "CheckResonatorSpectroscopy",
        get_task_type=lambda: "qubit",
        input_overrides={},
        batch_runner=_MeasuringRunner(),
    )

    with pytest.raises(TaskPersistenceError, match="recording its results failed") as raised:
        task_runner.execute_batch(task, MagicMock(), ["36", "40"], execution_record=MagicMock())

    assert measured == [["36", "40"]]
    # The other qid's history is still written.
    assert saved == ["36", "40"]
    assert type(raised.value.__cause__).__name__ == "AutoReconnect"
    assert aborts_batch_retry(raised.value)
