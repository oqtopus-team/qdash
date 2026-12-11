"""``TaskExecutor`` asks plugin before-hooks before a task runs for each qid."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.plugin_sdk import (
    BeforeEvent,
    BeforeTaskEvent,
    InputParameterModel,
    InterceptDecision,
    PluginEvent,
    RunParameterModel,
    TaskFailedEvent,
)
from qdash.workflow.engine.task import plugin_overrides
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.types import TaskExecutionError
from tests.qdash.workflow.engine.task.test_executor import MockSession, MockTask

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def failures() -> Iterator[list[PluginEvent]]:
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook("record", received.append, events=("task.failed",))
    yield received
    clear_event_bus()


@pytest.fixture
def state_manager() -> MagicMock:
    return MagicMock()


@pytest.fixture
def executor(state_manager: MagicMock) -> TaskExecutor:
    return TaskExecutor(
        state_manager=state_manager,
        calib_dir="/tmp/calib",
        execution_id="exec-001",
        task_manager_id="tm-001",
        result_processor=MagicMock(),
        data_saver=MagicMock(),
    )


def test_before_hooks_see_each_task_before_it_runs(
    executor: TaskExecutor, failures: list[PluginEvent]
) -> None:
    asked: list[BeforeEvent] = []

    def gate(event: BeforeEvent) -> None:
        asked.append(event)

    get_event_bus().register_before_hook("gate", gate, events=("task.before_run",))

    result = executor.execute_task(MockTask(), MockSession(), "0")  # ty: ignore[invalid-argument-type]

    assert result["success"] is True
    assert asked == [
        BeforeTaskEvent(
            execution_id="exec-001", task_name="CheckRabi", qid="0", backend="test-session"
        )
    ]
    assert failures == []


def test_a_denied_task_fails_without_running(
    executor: TaskExecutor, state_manager: MagicMock, failures: list[PluginEvent]
) -> None:
    get_event_bus().register_before_hook(
        "gate", lambda _: InterceptDecision(allow=False, reason="Q00 is parked")
    )
    task: Any = MockTask()
    task.run = MagicMock()

    with pytest.raises(TaskExecutionError, match="Q00 is parked"):
        executor.execute_task(task, MockSession(), "0")  # ty: ignore[invalid-argument-type]

    task.run.assert_not_called()
    [failure] = failures
    assert isinstance(failure, TaskFailedEvent)
    assert "Q00 is parked" in failure.error
    state_manager.end_task.assert_called_once_with("CheckRabi", "qubit", "0")


def test_a_denied_qid_stops_the_whole_batch(
    executor: TaskExecutor, failures: list[PluginEvent]
) -> None:
    def gate(event: BeforeEvent) -> InterceptDecision | None:
        if isinstance(event, BeforeTaskEvent) and event.qid == "1":
            return InterceptDecision(allow=False, reason="Q01 is parked")
        return None

    get_event_bus().register_before_hook("gate", gate)
    task: Any = MockTask()
    task.batch_run = MagicMock()

    with pytest.raises(TaskExecutionError, match="Q01 is parked"):
        executor.execute_batch(task, MockSession(), ["0", "1"])  # ty: ignore[invalid-argument-type]

    task.batch_run.assert_not_called()
    assert sorted(event.qid for event in failures if isinstance(event, TaskFailedEvent)) == [
        "0",
        "1",
    ]


def _overriding_task() -> Any:
    task: Any = MockTask()
    task.run_parameters = {"shots": RunParameterModel(value=1024, value_type="int")}
    task.input_parameters = {"param1": InputParameterModel(value=1.0)}
    return task


def test_before_hook_run_and_input_overrides_reach_the_task(
    executor: TaskExecutor, failures: list[PluginEvent]
) -> None:
    get_event_bus().register_before_hook(
        "first", lambda _: InterceptDecision(overrides={"run": {"shots": 1}, "input": {}})
    )
    get_event_bus().register_before_hook(
        "second",
        lambda _: InterceptDecision(
            overrides={"run_parameters": {"shots": {"value": 2048}}, "input": {"param1": 2.5}}
        ),
    )
    task = _overriding_task()

    result = executor.execute_task(task, MockSession(), "0")  # ty: ignore[invalid-argument-type]

    assert result["success"] is True
    assert task.run_parameters["shots"].value == 2048
    assert task.run_overrides == {"shots": 2048}
    assert task.input_overrides == {"param1": 2.5}
    assert failures == []


def test_unknown_or_malformed_overrides_are_logged_and_ignored(
    executor: TaskExecutor, failures: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    get_event_bus().register_before_hook(
        "gate",
        lambda _: InterceptDecision(
            overrides={
                "priority": "high",
                "run": ["shots"],
                "input": {"undeclared": 1.0, "param1": None},
            }
        ),
    )
    task = _overriding_task()

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        result = executor.execute_task(task, MockSession(), "0")  # ty: ignore[invalid-argument-type]

    assert result["success"] is True
    assert task.run_overrides == {}
    assert task.input_overrides == {}
    messages = caplog.text
    assert "'priority'" in messages
    assert "expected a mapping" in messages
    assert "undeclared" in messages
    assert "param1" in messages


def test_batch_applies_run_overrides_and_skips_input_overrides(
    executor: TaskExecutor, failures: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    def gate(event: BeforeEvent) -> InterceptDecision:
        assert isinstance(event, BeforeTaskEvent)
        shots = 100 if event.qid == "0" else 200
        return InterceptDecision(overrides={"run": {"shots": shots}, "input": {"param1": 3.0}})

    get_event_bus().register_before_hook("gate", gate)
    task = _overriding_task()

    with caplog.at_level(logging.WARNING, logger=plugin_overrides.__name__):
        executor.execute_batch(task, MockSession(), ["0", "1"])  # ty: ignore[invalid-argument-type]

    assert task.run_parameters["shots"].value == 200
    assert task.input_overrides == {}
    assert "batch execution does not support" in caplog.text
    assert failures == []
