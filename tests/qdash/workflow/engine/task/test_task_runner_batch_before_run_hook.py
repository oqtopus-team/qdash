"""``execute_batch`` runs the backend's ``BeforeTaskRunHook`` for every qid before it measures."""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import BackendCapability, BaseBackend, BeforeTaskRunHook, RunParameterModel
from qdash.workflow.engine.task.errors import aborts_batch_retry
from qdash.workflow.engine.task.runner import TaskRunner
from qdash.workflow.engine.task.types import TaskExecutionError
from tests.qdash.workflow.engine.task.test_task_runner_batch_runner import RunnerTask


@dataclass(frozen=True)
class _RecordingHook(BeforeTaskRunHook):
    """Records each check in the task's event log and refuses the qids in ``refuse``."""

    events: list[str] = field(default_factory=list, compare=False)
    refuse: dict[str, Exception] = field(default_factory=dict, compare=False)

    @override
    def before_task_run(self, task_name: str, qid: str) -> None:
        self.events.append(f"before_task_run:{task_name}:{qid}")
        if qid in self.refuse:
            raise self.refuse[qid]


class _HookedBackend(BaseBackend):
    name = "fake"

    def __init__(self, hook: _RecordingHook) -> None:
        super().__init__()
        self._hook = hook

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    @override
    def is_connected(self) -> bool:
        return True

    @override
    def version(self) -> str:
        return "0"

    @override
    def get_instance(self) -> object:
        return object()

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (self._hook,)


@pytest.fixture
def state() -> MagicMock:
    manager = MagicMock()
    manager.get_task.return_value = QubitTaskModel(
        name="CheckRunner", qid="0", task_id="task-001", status=TaskStatusModel.RUNNING
    )
    return manager


def _task_runner(state: MagicMock) -> TaskRunner:
    data_saver = MagicMock()
    data_saver.save_figures.return_value = ([], [])
    data_saver.save_raw_data.return_value = []
    result_processor = MagicMock()
    result_processor.attach_metadata.return_value = {}
    return TaskRunner(
        state=state,
        calib_dir="/tmp/calib",
        execution_id="exec-001",
        task_manager_id="tm-001",
        result_processor=result_processor,
        data_saver=data_saver,
    )


def _measurements(events: list[str]) -> list[str]:
    return [
        event for event in events if event.startswith(("before_task_run", "run:", "prepare_mux"))
    ]


def test_each_qid_is_checked_once_before_the_runner_measures(state: MagicMock) -> None:
    task = RunnerTask()
    backend = _HookedBackend(_RecordingHook(events=task.events))

    _, results = _task_runner(state).execute_batch(task, backend, ["0", "4", "8"])

    assert all(result.success for result in results.values())
    assert _measurements(task.events) == [
        "prepare_mux_participants",
        "before_task_run:CheckRunner:0",
        "before_task_run:CheckRunner:4",
        "before_task_run:CheckRunner:8",
        "run:0,4,8",
    ]


def test_a_legacy_backend_level_hook_runs_for_each_qid(state: MagicMock) -> None:
    task = RunnerTask()

    class _LegacySession:
        name = "legacy-session"

        def before_task_run(self, task_name: str, qid: str) -> None:
            task.events.append(f"before_task_run:{task_name}:{qid}")

    _task_runner(state).execute_batch(
        task,
        _LegacySession(),  # ty: ignore[invalid-argument-type]
        ["0", "4"],
    )

    assert _measurements(task.events) == [
        "prepare_mux_participants",
        "before_task_run:CheckRunner:0",
        "before_task_run:CheckRunner:4",
        "run:0,4",
    ]


def test_a_refused_qid_fails_the_batch_before_any_hardware_work(
    state: MagicMock,
) -> None:
    task = RunnerTask()
    hook = _RecordingHook(events=task.events, refuse={"4": RuntimeError("Q04 element offline")})

    with pytest.raises(TaskExecutionError, match="Q04 element offline") as caught:
        _task_runner(state).execute_batch(task, _HookedBackend(hook), ["0", "4", "8"])

    # The batch stops at the refused qid and never measures.
    assert _measurements(task.events) == [
        "prepare_mux_participants",
        "before_task_run:CheckRunner:0",
        "before_task_run:CheckRunner:4",
    ]
    assert not any(event.startswith(("postprocess", "extract")) for event in task.events)
    # Nothing ran, so the call runner may still retry the healthy MUXes on their own.
    assert not aborts_batch_retry(caught.value)
    failed = [call.args[3] for call in state.update_task_status_to_failed.call_args_list]
    assert failed == ["0", "4", "8"]
    ended = [call.args[2] for call in state.end_task.call_args_list]
    assert ended == ["0", "4", "8"]


def test_a_validation_error_from_the_check_reaches_the_caller_unwrapped(
    state: MagicMock,
) -> None:
    task = RunnerTask()
    refusal = ValueError("Q00 has no element")
    hook = _RecordingHook(events=task.events, refuse={"0": refusal})

    with pytest.raises(ValueError, match="Q00 has no element") as caught:
        _task_runner(state).execute_batch(task, _HookedBackend(hook), ["0", "4"])

    assert caught.value is refusal
    assert "run:0,4" not in task.events


def test_the_post_run_parameters_are_not_recorded_when_the_check_refuses(
    state: MagicMock,
) -> None:
    task = RunnerTask()
    task.batch_runner.changed = {"0": {"shots": RunParameterModel(value=4096, value_type="int")}}
    hook = _RecordingHook(events=task.events, refuse={"0": RuntimeError("busy")})

    with pytest.raises(TaskExecutionError, match="busy"):
        _task_runner(state).execute_batch(task, _HookedBackend(hook), ["0"])

    assert "run:0" not in task.events
    recorded = [call.args[1]["shots"]["value"] for call in state.put_run_parameters.call_args_list]
    assert recorded == [128]
