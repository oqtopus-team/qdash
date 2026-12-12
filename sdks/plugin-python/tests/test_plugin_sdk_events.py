"""The lifecycle event contracts plugin hooks receive."""

from __future__ import annotations

import dataclasses

import pytest

from qdash.plugin_sdk import (
    AgentInterventionEvent,
    AgentSessionEvent,
    BeforeExecutionEvent,
    BeforeTaskEvent,
    EventListener,
    ExecutionCompletedEvent,
    ExecutionStartedEvent,
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    InterceptDecision,
    ParametersUpdatedEvent,
    PluginEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)

EVENT_TYPES = {
    ExecutionStartedEvent: "execution.started",
    ExecutionCompletedEvent: "execution.completed",
    TaskCompletedEvent: "task.completed",
    TaskFailedEvent: "task.failed",
    ParametersUpdatedEvent: "parameters.updated",
    ForumPostCreatedEvent: "forum.post.created",
    ForumReplyCreatedEvent: "forum.reply.created",
    ForumStatusChangedEvent: "forum.status.changed",
    AgentInterventionEvent: "agent.intervention",
    AgentSessionEvent: "agent.session",
    BeforeExecutionEvent: "execution.before_start",
    BeforeTaskEvent: "task.before_run",
}


@pytest.mark.parametrize(("event_class", "event_type"), EVENT_TYPES.items())
def test_each_event_names_its_type(event_class: type[PluginEvent], event_type: str) -> None:
    event = event_class()

    assert event.event_type == event_type
    assert isinstance(event, PluginEvent)
    assert event.project_id is None
    assert event.chip_id is None


def test_event_types_are_unique_and_not_fields() -> None:
    assert len(set(EVENT_TYPES.values())) == len(EVENT_TYPES)
    assert PluginEvent.event_type == ""
    assert "event_type" not in {field.name for field in dataclasses.fields(TaskFailedEvent)}


@pytest.mark.parametrize("event_class", EVENT_TYPES)
def test_events_are_immutable(event_class: type[PluginEvent]) -> None:
    event = event_class(project_id="p1")

    with pytest.raises(dataclasses.FrozenInstanceError):
        event.project_id = "p2"  # ty: ignore[invalid-assignment]


def test_events_are_keyword_only() -> None:
    with pytest.raises(TypeError):
        TaskFailedEvent("p1")  # ty: ignore[too-many-positional-arguments]


def test_events_carry_their_fields() -> None:
    event = ParametersUpdatedEvent(
        project_id="p1",
        chip_id="64Q",
        qid="3",
        parameter_names=("t1", "t2_echo"),
        source="manual_edit",
        username="alice",
    )

    assert event == ParametersUpdatedEvent(
        project_id="p1",
        chip_id="64Q",
        qid="3",
        parameter_names=("t1", "t2_echo"),
        source="manual_edit",
        username="alice",
    )
    assert ForumPostCreatedEvent(target="3").target == "3"


def test_an_object_with_on_event_is_a_listener() -> None:
    class Listener:
        def on_event(self, event: PluginEvent) -> None:
            pass

    assert isinstance(Listener(), EventListener)
    assert not isinstance(object(), EventListener)


def test_intervention_event_awaits_an_expert_only_while_open() -> None:
    assert AgentInterventionEvent(action="opened", status="open").awaits_expert
    assert not AgentInterventionEvent(action="stop", status="stopped").awaits_expert


def test_intercept_decision_isolates_nested_overrides() -> None:
    run = {"shots": 64, "delays": [0, 10]}
    source = {"run": run}
    decision = InterceptDecision(overrides=source)

    run["shots"] = 1
    run["delays"].append(20)
    source["input"] = {"qubit_frequency": 5.0}

    assert decision.overrides == {"run": {"shots": 64, "delays": (0, 10)}}


def test_intercept_decision_overrides_are_deeply_read_only() -> None:
    decision = InterceptDecision(overrides={"run": {"shots": 64, "delays": [0, 10]}})
    run = decision.overrides["run"]

    with pytest.raises(TypeError):
        decision.overrides["input"] = {}  # ty: ignore[invalid-assignment]
    with pytest.raises(TypeError):
        run["shots"] = 1
    with pytest.raises(AttributeError):
        run["delays"].append(20)
    assert decision.overrides == {"run": {"shots": 64, "delays": (0, 10)}}


def test_intercept_decision_accepts_another_decisions_overrides() -> None:
    first = InterceptDecision(overrides={"run": {"shots": 64}})

    merged = InterceptDecision(overrides={**first.overrides, "tags": ["a"]})

    assert merged.overrides == {"run": {"shots": 64}, "tags": ("a",)}
