"""``ExecutionRecord`` asks before-hooks before it starts and tells hooks when it ends."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import PluginInterceptionError, clear_event_bus, get_event_bus
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.plugin_sdk import (
    BeforeEvent,
    BeforeExecutionEvent,
    ExecutionCompletedEvent,
    ExecutionStartedEvent,
    InterceptDecision,
    PluginEvent,
)
from qdash.repository.execution import MongoExecutionRepository
from qdash.repository.execution_finalizer import finalize_executions_by_flow_run_id
from qdash.workflow.engine.execution.record import ExecutionRecord
from tests.qdash.workflow.engine.execution.test_record import MockExecutionRepository

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@pytest.fixture
def events() -> Iterator[list[PluginEvent]]:
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook(
        "record", received.append, events=("execution.started", "execution.completed")
    )
    yield received
    clear_event_bus()


def _record(repository: MockExecutionRepository) -> ExecutionRecord:
    return ExecutionRecord.create(
        username="alice",
        execution_id="exec-001",
        calib_data_path="/tmp/calib",
        chip_id="chip-1",
        name="Daily",
        project_id="project-1",
        repository=repository,
        backend="qubex_emulator",
        qids=["0", "1"],
    )


def _completed(status: str) -> ExecutionCompletedEvent:
    return ExecutionCompletedEvent(
        project_id="project-1",
        chip_id="chip-1",
        execution_id="exec-001",
        username="alice",
        backend="qubex_emulator",
        status=status,
    )


@pytest.mark.parametrize(
    ("finish", "status"),
    [
        (lambda record: record.complete(), "completed"),
        (lambda record: record.fail("boom"), "failed"),
        (lambda record: record.cancel(), "cancelled"),
    ],
)
def test_every_run_emits_started_and_completed(
    events: list[PluginEvent], finish: Callable[[ExecutionRecord], object], status: str
) -> None:
    repository = MockExecutionRepository()
    record = _record(repository)

    record.start()
    finish(record.reload())

    assert events == [
        ExecutionStartedEvent(
            project_id="project-1",
            chip_id="chip-1",
            execution_id="exec-001",
            username="alice",
            backend="qubex_emulator",
        ),
        _completed(status),
    ]


def test_closing_a_closed_execution_does_not_emit_again(events: list[PluginEvent]) -> None:
    repository = MockExecutionRepository()
    record = _record(repository)
    record.start()
    record.reload().complete()

    record.reload().fail("late failure")

    assert [type(event) for event in events] == [ExecutionStartedEvent, ExecutionCompletedEvent]


def test_two_handles_ending_one_execution_emit_once(events: list[PluginEvent]) -> None:
    repository = MockExecutionRepository()
    _record(repository).start()
    # Both handles still hold the execution as running in memory.
    first = ExecutionRecord.from_existing("exec-001", repository=repository)
    second = ExecutionRecord.from_existing("exec-001", repository=repository)
    assert first is not None
    assert second is not None

    first.complete()
    second.fail("late failure")

    assert [type(event) for event in events] == [ExecutionStartedEvent, ExecutionCompletedEvent]


def test_a_run_ending_after_the_finalizer_closed_it_does_not_emit(
    init_db: Any, events: list[PluginEvent]
) -> None:
    record = ExecutionRecord.create(
        username="alice",
        execution_id="exec-001",
        calib_data_path="/tmp/calib",
        chip_id="chip-1",
        note={"flow_run_id": "flow-1"},
        project_id="project-1",
        repository=MongoExecutionRepository(),
    )
    record.start()
    finalize_executions_by_flow_run_id(
        project_id="project-1",
        flow_run_id="flow-1",
        status="cancelled",
        message="cancelled",
        close_tasks=False,
        release_lock=False,
    )

    record.fail("worker noticed the cancellation")

    assert [(type(event), getattr(event, "status", None)) for event in events] == [
        (ExecutionStartedEvent, None),
        (ExecutionCompletedEvent, "cancelled"),
    ]


def test_before_hooks_see_the_execution_about_to_start(events: list[PluginEvent]) -> None:
    asked: list[BeforeEvent] = []

    def gate(event: BeforeEvent) -> None:
        asked.append(event)

    get_event_bus().register_before_hook("gate", gate)

    _record(MockExecutionRepository()).start()

    assert asked == [
        BeforeExecutionEvent(
            project_id="project-1",
            chip_id="chip-1",
            execution_id="exec-001",
            username="alice",
            backend="qubex_emulator",
            name="Daily",
            qids=("0", "1"),
        )
    ]


def test_a_denied_execution_is_failed_and_never_started(events: list[PluginEvent]) -> None:
    get_event_bus().register_before_hook(
        "gate", lambda _: InterceptDecision(allow=False, reason="fridge warming up")
    )
    repository = MockExecutionRepository()
    record = _record(repository)

    with pytest.raises(PluginInterceptionError, match="fridge warming up"):
        record.start()

    assert record.status == ExecutionStatusModel.FAILED
    assert repository.stored_model is not None
    assert repository.stored_model.status == ExecutionStatusModel.FAILED
    assert "fridge warming up" in repository.stored_model.message
    assert repository.stored_model.start_at is None
    assert events == [_completed("failed")]


def test_before_hook_note_and_tags_overrides_are_merged(
    events: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    get_event_bus().register_before_hook(
        "first",
        lambda _: InterceptDecision(overrides={"note": {"fridge": "A"}, "tags": ["gated"]}),
    )
    get_event_bus().register_before_hook(
        "second",
        lambda _: InterceptDecision(
            overrides={
                "note": {"fridge": "B", "stage_results": {}, "ticket": 42},
                "tags": ("daily", "lab"),
                "priority": "high",
            }
        ),
    )
    repository = MockExecutionRepository()
    record = ExecutionRecord.create(
        username="alice",
        execution_id="exec-001",
        calib_data_path="/tmp/calib",
        chip_id="chip-1",
        tags=["daily"],
        repository=repository,
    )

    with caplog.at_level(logging.WARNING, logger="qdash.workflow.engine.execution.record"):
        record.start()

    assert repository.stored_model is not None
    # The later hook wins on a shared key, so "first"'s tags are replaced.
    assert repository.stored_model.tags == ["daily", "lab"]
    assert repository.stored_model.note == {"fridge": "B", "ticket": 42}
    assert "'priority'" in caplog.text
    assert "'stage_results'" in caplog.text


def test_nested_note_overrides_are_stored_as_plain_json(events: list[PluginEvent]) -> None:
    get_event_bus().register_before_hook(
        "gate",
        lambda _: InterceptDecision(
            overrides={"note": {"fridge": {"stage": "mxc", "temps_mk": [12, 15]}}}
        ),
    )
    repository = MockExecutionRepository()
    record = _record(repository)

    record.start()

    assert repository.stored_model is not None
    fridge = repository.stored_model.note["fridge"]
    # The decision holds read-only copies; the stored note gets plain dicts and lists.
    assert fridge == {"stage": "mxc", "temps_mk": [12, 15]}
    assert type(fridge) is dict
    assert type(fridge["temps_mk"]) is list


def test_malformed_execution_overrides_are_ignored(
    events: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    get_event_bus().register_before_hook(
        "gate", lambda _: InterceptDecision(overrides={"note": ["x"], "tags": [1, 2]})
    )
    repository = MockExecutionRepository()
    record = _record(repository)

    with caplog.at_level(logging.WARNING, logger="qdash.workflow.engine.execution.record"):
        record.start()

    assert record.status == ExecutionStatusModel.RUNNING
    assert record.tags == []
    assert record.note.extra == {}
    assert "override 'note'" in caplog.text
    assert "override 'tags'" in caplog.text


def test_before_hook_cannot_replace_lifecycle_note_keys(
    events: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    get_event_bus().register_before_hook(
        "gate",
        lambda _: InterceptDecision(
            overrides={"note": {"flow_run_id": "forged", "calibration_run_id": "x", "lab": "B"}}
        ),
    )
    repository = MockExecutionRepository()
    record = ExecutionRecord.create(
        username="alice",
        execution_id="exec-001",
        calib_data_path="/tmp/calib",
        chip_id="chip-1",
        note={"flow_run_id": "flow-1"},
        repository=repository,
    )

    with caplog.at_level(logging.WARNING, logger="qdash.workflow.engine.execution.record"):
        record.start()

    assert repository.stored_model is not None
    assert repository.stored_model.note == {"flow_run_id": "flow-1", "lab": "B"}
    assert "'flow_run_id'" in caplog.text
    assert "'calibration_run_id'" in caplog.text


@pytest.mark.parametrize("key", ["segment", "runtime", "quarantine", "v2_segment"])
def test_before_hook_cannot_replace_what_the_workflow_engine_records(
    events: list[PluginEvent], caplog: pytest.LogCaptureFixture, key: str
) -> None:
    get_event_bus().register_before_hook(
        "gate", lambda _: InterceptDecision(overrides={"note": {key: "forged", "lab": "B"}})
    )
    repository = MockExecutionRepository()
    recorded = {"segment_id": "segment-1", "step_keys": ["freq"]}
    record = ExecutionRecord.create(
        username="alice",
        execution_id="exec-001",
        calib_data_path="/tmp/calib",
        chip_id="chip-1",
        note={key: recorded},
        repository=repository,
    )

    with caplog.at_level(logging.WARNING, logger="qdash.workflow.engine.execution.record"):
        record.start()

    assert repository.stored_model is not None
    assert repository.stored_model.note == {key: recorded, "lab": "B"}
    assert f"'{key}'" in caplog.text


def test_non_json_note_overrides_are_skipped(
    events: list[PluginEvent], caplog: pytest.LogCaptureFixture
) -> None:
    get_event_bus().register_before_hook(
        "gate",
        lambda _: InterceptDecision(
            overrides={
                "note": {
                    "bad": object(),
                    "nan": float("nan"),
                    "int_keys": {1: "a"},
                    "huge": 2**100,
                    "null_key": {"bad\0key": "v"},
                    "outer\0key": "v",
                    "good": "ok",
                    "nested": {"a": [1, 2.5, None, True]},
                }
            }
        ),
    )
    repository = MockExecutionRepository()
    record = _record(repository)

    with caplog.at_level(logging.WARNING, logger="qdash.workflow.engine.execution.record"):
        record.start()

    assert record.status == ExecutionStatusModel.RUNNING
    assert repository.stored_model is not None
    assert repository.stored_model.note == {"good": "ok", "nested": {"a": [1, 2.5, None, True]}}
    for key in ("'bad'", "'nan'", "'int_keys'", "'huge'", "'null_key'", "'outer\\x00key'"):
        assert key in caplog.text
