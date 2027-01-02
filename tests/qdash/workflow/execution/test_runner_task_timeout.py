"""A Prefect task timeout fails the runs it left running instead of leaving them ``running``.

On ``timeout_seconds`` Prefect cancels the task with a ``BaseException`` that the
task runner does not catch, so the runs stay ``running``, and then raises
``TaskRunTimeoutError`` to ``ExecutionRunner``. These tests stand in for the Prefect
task runners with one that starts the runs and raises that error.
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest

from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.datamodel.task import CalibDataModel, TaskStatusModel
from qdash.plugin_sdk import PluginEvent, TaskFailedEvent, TaskTypes
from qdash.workflow.execution.config import ExecutionConfig
from qdash.workflow.execution.runner import ExecutionRunner
from qdash.workflow.execution.task.runner import TaskRunner

if TYPE_CHECKING:
    from qdash.workflow.execution.task.context import TaskRunContext

QIDS = ["0", "1", "2", "3"]
TASK = "CheckQubitSpectroscopy"
TIMEOUT_MESSAGE = "Scope timed out after 7200.0 second(s)."


class TaskRunTimeoutError(TimeoutError):
    """Mirrors ``prefect.task_engine.TaskRunTimeoutError`` (the test suite stubs Prefect)."""


class TimedOutRun:
    """Starts the runs, applies ``outcomes`` to some of them, then times out."""

    def __init__(self, runner: ExecutionRunner, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runner = runner
        self.outcomes: dict[str, TaskStatusModel] = {}
        self.history = MagicMock()
        self.context: TaskRunContext | None = None
        monkeypatch.setattr(
            runner,
            "_plan_task_run",
            lambda name, *_args: (SimpleNamespace(name=name), TaskTypes.QUBIT, True),
        )
        monkeypatch.setattr(runner, "_run_prefect_task", self._run_single)
        monkeypatch.setattr(runner, "_run_prefect_batch_task", self._run_batch)

    def _run(self, context: "TaskRunContext", qids: list[str]) -> None:
        self.context = context
        # The real recorder writes to MongoDB.
        context.runner.history_recorder = self.history
        for qid in qids:
            context.state.start_task(TASK, TaskTypes.QUBIT, qid)
            outcome = self.outcomes.get(qid)
            if outcome == TaskStatusModel.COMPLETED:
                context.state.update_task_status_to_completed(TASK, "Completed", "qubit", qid)
            elif outcome == TaskStatusModel.FAILED:
                context.state.update_task_status_to_failed(TASK, "own error", "qubit", qid)
        raise TaskRunTimeoutError(TIMEOUT_MESSAGE)

    def _run_single(self, _task: Any, context: "TaskRunContext", qid: str) -> "TaskRunContext":
        self._run(context, [qid])
        raise AssertionError("unreachable")

    def _run_batch(
        self, _task: Any, context: "TaskRunContext", qids: list[str], *, mux_fanout: Any = None
    ) -> "TaskRunContext":
        self._run(context, qids)
        raise AssertionError("unreachable")

    def status(self, qid: str) -> tuple[TaskStatusModel, str]:
        assert self.context is not None
        task = self.context.state.get_task(TASK, TaskTypes.QUBIT, qid)
        return task.status, task.message

    def end_times(self, *qids: str) -> bool:
        """Whether every qid's run was ended (its end time recorded)."""
        assert self.context is not None
        state = self.context.state
        return all(state.get_task(TASK, TaskTypes.QUBIT, qid).end_at for qid in qids)

    def recorded(self) -> dict[str, TaskStatusModel]:
        """Status of each history write, keyed by qid (the last write wins)."""
        return {
            call.args[0].qid: call.args[0].status
            for call in self.history.record_task_result.call_args_list
        }


def _failed(events: list[PluginEvent]) -> list[TaskFailedEvent]:
    """The events, all of which must be ``task.failed``."""
    failed = [event for event in events if isinstance(event, TaskFailedEvent)]
    assert len(failed) == len(events)
    return failed


@pytest.fixture
def events() -> Iterator[list[PluginEvent]]:
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook(
        "record", received.append, events=("task.completed", "task.failed")
    )
    yield received
    clear_event_bus()


@pytest.fixture
def record() -> MagicMock:
    execution = MagicMock(chip_id="chip-1", project_id="project-1")
    execution.state.project_id = "project-1"
    execution.merge_calib_data.return_value = MagicMock(name="finalized")
    return execution


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: MagicMock) -> TimedOutRun:
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=QIDS,
        execution_id="exec-1",
        project_id="project-1",
        backend_name="qubex_emulator",
    )
    runner = ExecutionRunner(config)
    runner._task_context = cast(
        "TaskRunContext",
        SimpleNamespace(
            calib_dir=str(tmp_path),
            calib_data=CalibDataModel(qubit={q: {} for q in QIDS}, coupling={}),
        ),
    )
    runner._execution_record = record
    return TimedOutRun(runner, monkeypatch)


def test_single_run_timeout_is_recorded_as_failed(
    run: TimedOutRun, record: MagicMock, events: list[PluginEvent]
) -> None:
    with pytest.raises(TaskRunTimeoutError, match="Scope timed out"):
        run.runner.run_task(TASK, "0")

    assert run.status("0") == (TaskStatusModel.FAILED, TIMEOUT_MESSAGE)
    assert run.recorded() == {"0": TaskStatusModel.FAILED}
    record.merge_calib_data.assert_called_once()
    assert run.runner._execution_record is record.merge_calib_data.return_value
    assert [(event.qid, event.error) for event in _failed(events)] == [("0", TIMEOUT_MESSAGE)]


def test_batch_timeout_fails_only_the_runs_still_running(
    run: TimedOutRun, events: list[PluginEvent]
) -> None:
    run.outcomes = {"1": TaskStatusModel.COMPLETED, "2": TaskStatusModel.FAILED}

    with pytest.raises(TaskRunTimeoutError):
        run.runner.run_task_batch(TASK, QIDS)

    assert run.status("0") == (TaskStatusModel.FAILED, TIMEOUT_MESSAGE)
    assert run.status("1") == (TaskStatusModel.COMPLETED, "Completed")
    assert run.status("2") == (TaskStatusModel.FAILED, "own error")
    assert run.status("3") == (TaskStatusModel.FAILED, TIMEOUT_MESSAGE)
    assert run.recorded() == {"0": TaskStatusModel.FAILED, "3": TaskStatusModel.FAILED}
    assert sorted(event.qid for event in _failed(events)) == ["0", "3"]


def test_failure_already_recorded_by_the_task_runner_is_not_recorded_again(
    run: TimedOutRun, record: MagicMock, events: list[PluginEvent]
) -> None:
    run.outcomes = dict.fromkeys(QIDS, TaskStatusModel.FAILED)

    with pytest.raises(TaskRunTimeoutError):
        run.runner.run_task_batch(TASK, QIDS)

    assert {run.status(qid) for qid in QIDS} == {(TaskStatusModel.FAILED, "own error")}
    run.history.record_task_result.assert_not_called()
    record.merge_calib_data.assert_not_called()
    assert run.runner._execution_record is record
    assert events == []


def test_history_error_on_one_qid_still_fails_the_others(
    run: TimedOutRun, record: MagicMock, events: list[PluginEvent]
) -> None:
    def record_task_result(task: Any, _execution: Any) -> None:
        if task.qid == "0":
            raise RuntimeError("history store unavailable")

    run.history.record_task_result.side_effect = record_task_result

    with pytest.raises(TaskRunTimeoutError, match="Scope timed out") as raised:
        run.runner.run_task_batch(TASK, ["0", "1"])

    assert raised.value.__cause__ is None
    assert run.status("1") == (TaskStatusModel.FAILED, TIMEOUT_MESSAGE)
    assert run.status("0") == (TaskStatusModel.FAILED, TIMEOUT_MESSAGE)
    assert run.end_times("0", "1")
    assert [call.args[0].qid for call in run.history.record_task_result.call_args_list] == [
        "0",
        "1",
    ]
    assert sorted(event.qid for event in _failed(events)) == ["0", "1"]
    record.merge_calib_data.assert_called_once()


@pytest.mark.parametrize(
    "entry",
    [
        lambda runner: runner.run_task(TASK, "0"),
        lambda runner: runner.run_task_batch(TASK, ["0", "1"]),
    ],
    ids=["single", "batch"],
)
def test_error_while_failing_runs_keeps_the_timeout(
    run: TimedOutRun,
    monkeypatch: pytest.MonkeyPatch,
    entry: Callable[[ExecutionRunner], Any],
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("history store unavailable")

    monkeypatch.setattr(TaskRunner, "fail_running_tasks", broken)

    with pytest.raises(TaskRunTimeoutError, match="Scope timed out") as raised:
        entry(run.runner)

    assert raised.value.__cause__ is None
    assert run.status("0")[0] == TaskStatusModel.RUNNING


@pytest.mark.parametrize("timeout", [None, 7200, 30.5])
def test_the_task_timeout_reaches_prefect_as_is(
    tmp_path: Path, record: MagicMock, timeout: float | None
) -> None:
    """``None`` (no limit, as every Qubex task) and a number both reach ``with_options``."""
    runner = ExecutionRunner(
        ExecutionConfig(
            username="alice",
            chip_id="chip-1",
            qids=QIDS,
            execution_id="exec-1",
            project_id="project-1",
            backend_name="qubex_emulator",
        )
    )
    runner._execution_record = record
    runner._backend = cast("Any", MagicMock())
    finished = MagicMock(name="finished")
    prefect_task = MagicMock()
    prefect_task.with_options.return_value.return_value = (finished, "context")
    task_instance = cast("Any", SimpleNamespace(name=TASK, timeout=timeout))

    executed = runner._invoke_prefect_task(
        prefect_task, task_instance, cast("Any", SimpleNamespace(calib_dir=str(tmp_path))), qid="0"
    )

    prefect_task.with_options.assert_called_once_with(
        timeout_seconds=timeout, task_run_name=TASK, log_prints=True
    )
    assert executed == "context"
    assert runner.execution_record is finished
