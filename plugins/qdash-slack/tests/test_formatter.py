"""Slack messages built from each event type."""

import json
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from qdash.plugin_sdk import (
    AgentInterventionEvent,
    AgentSessionEvent,
    ExecutionCompletedEvent,
    ExecutionStartedEvent,
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    ParametersUpdatedEvent,
    PluginEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash_slack.formatter import (
    MAX_FIELD_CHARS,
    MAX_SECTION_CHARS,
    format_event_payload,
    trim,
)


def _texts(payload: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for block in payload["blocks"]:
        if "text" in block:
            texts.append(block["text"]["text"])
        texts.extend(item["text"] for item in block.get("fields", []))
    return texts


def _header(payload: dict[str, Any]) -> str:
    header = payload["blocks"][0]
    assert header["type"] == "header"
    return str(header["text"]["text"])


def test_task_completed() -> None:
    payload = format_event_payload(
        TaskCompletedEvent(
            chip_id="64Qv3",
            project_id="lab",
            execution_id="20260101-001",
            task_name="CheckRabi",
            qid="12",
            backend="qubex",
            status="completed",
        )
    )

    assert payload["text"] == "Task completed: CheckRabi: CheckRabi on 12"
    assert _header(payload) == "Task completed: CheckRabi"
    texts = _texts(payload)
    for expected in ("*Target*\n12", "*Status*\ncompleted", "*Execution*\n20260101-001"):
        assert expected in texts
    assert "*Chip*\n64Qv3" in texts


# Task output an exception can carry: a URL with a password and a token.
SECRET_ERROR = (
    "connect failed: https://lab:hunter2-pw@instrument.example/api token=xoxb-123456-secret-token"
)
SECRET_PARTS = ("hunter2-pw", "xoxb-123456-secret-token", "instrument.example", "connect failed")


def _failed(error: str = SECRET_ERROR) -> TaskFailedEvent:
    return TaskFailedEvent(
        chip_id="64Qv3",
        execution_id="20260101-001",
        task_name="CheckT1",
        qid="3",
        backend="qubex",
        error=error,
    )


def test_task_failed_leaves_the_error_out_by_default() -> None:
    payload = format_event_payload(_failed())

    posted = json.dumps(payload)
    for part in SECRET_PARTS:
        assert part not in posted
    assert _header(payload) == "Task failed: CheckT1"
    assert payload["text"] == "Task failed: CheckT1: CheckT1 on 3"
    texts = _texts(payload)
    for expected in (
        "*Task*\nCheckT1",
        "*Target*\n3",
        "*Backend*\nqubex",
        "*Execution*\n20260101-001",
    ):
        assert expected in texts
    assert texts[-1] == "The task failed. Open the execution in QDash for the error details."


def test_task_failed_shows_the_error_when_the_deployment_opts_in() -> None:
    payload = format_event_payload(_failed("fit did not converge"), include_error_details=True)

    assert _header(payload) == "Task failed: CheckT1"
    assert "Error:\nfit did not converge" in _texts(payload)
    assert "*Project*\n" not in "".join(_texts(payload))


def test_opted_in_error_details_quote_the_whole_error() -> None:
    posted = json.dumps(format_event_payload(_failed(), include_error_details=True))

    for part in SECRET_PARTS:
        assert part in posted


def test_parameters_updated() -> None:
    payload = format_event_payload(
        ParametersUpdatedEvent(
            qid="0-1",
            parameter_names=("cr_amplitude", "zx90_duration"),
            source="manual",
            username="alice",
        )
    )

    assert payload["text"] == "Parameters updated: 0-1: cr_amplitude, zx90_duration"
    assert "*Parameters*\ncr_amplitude, zx90_duration" in _texts(payload)
    assert "*User*\nalice" in _texts(payload)


@pytest.mark.parametrize(
    "event_type", [ForumPostCreatedEvent, ForumReplyCreatedEvent, ForumStatusChangedEvent]
)
def test_forum_thread_link(
    event_type: type[ForumPostCreatedEvent | ForumReplyCreatedEvent | ForumStatusChangedEvent],
) -> None:
    url = "https://qdash.example.org/forum/t1?project=p1"
    assert _links(format_event_payload(event_type(url=url))) == [
        f"<{url}|Open the thread in QDash>"
    ]
    assert _links(format_event_payload(event_type())) == []
    assert _links(format_event_payload(event_type(url=url + "|fake>"))) == []


def test_forum_post_created() -> None:
    payload = format_event_payload(
        ForumPostCreatedEvent(
            post_id="p1",
            title="Q12 drifted",
            content="T1 dropped overnight",
            author="bob",
            category="issue",
            target="12",
        )
    )

    assert payload["text"] == "Forum post: Q12 drifted: bob posted Q12 drifted"
    texts = _texts(payload)
    assert "T1 dropped overnight" in texts
    assert "*Target*\n12" in texts


def test_forum_post_without_title() -> None:
    payload = format_event_payload(ForumPostCreatedEvent(content="+1"))

    assert _header(payload) == "Forum post: Forum thread"


def test_forum_reply_created() -> None:
    payload = format_event_payload(
        ForumReplyCreatedEvent(
            post_id="r1",
            thread_id="t1",
            title="Q12 drifted",
            content="Recalibrated",
            author="alice",
            target="12",
        )
    )

    assert payload["text"] == "Forum reply: Q12 drifted: alice replied to Q12 drifted"
    assert "Recalibrated" in _texts(payload)


def test_forum_status_changed() -> None:
    payload = format_event_payload(
        ForumStatusChangedEvent(
            post_id="t1", title="Q12 drifted", status="resolved", username="bob"
        )
    )

    assert _header(payload) == "Forum thread resolved: Q12 drifted"
    assert "*Status*\nresolved" in _texts(payload)


def test_user_text_cannot_inject_slack_markup() -> None:
    payload = format_event_payload(
        ForumPostCreatedEvent(title="t", content="<!channel> see <https://evil|here> & more")
    )

    body = _texts(payload)[-1]
    assert "<" not in body
    assert ">" not in body
    assert body == "&lt;!channel&gt; see &lt;https://evil|here&gt; &amp; more"


def test_long_values_are_trimmed_below_slack_limits() -> None:
    payload = format_event_payload(
        TaskFailedEvent(task_name="T" * 500, qid="Q" * 5000, error="e" * 10_000),
        include_error_details=True,
    )

    assert len(_header(payload)) == 150
    assert _header(payload).endswith("…")
    assert len(payload["text"]) <= MAX_SECTION_CHARS
    for block in payload["blocks"][1:]:
        if "text" in block:
            assert len(block["text"]["text"]) <= MAX_SECTION_CHARS
        for item in block.get("fields", []):
            assert len(item["text"]) <= MAX_FIELD_CHARS
    assert _texts(payload)[-1].endswith("…")


@pytest.mark.parametrize(("text", "limit", "expected"), [("abc", 3, "abc"), ("abcd", 3, "ab…")])
def test_trim(text: str, limit: int, expected: str) -> None:
    assert trim(text, limit) == expected


def test_an_event_without_a_layout_lists_its_fields() -> None:
    @dataclass(frozen=True, kw_only=True)
    class LabEvent(PluginEvent):
        event_type: ClassVar[str] = "lab.fridge_warmed"
        stage: str = ""
        note: str = ""

    payload = format_event_payload(LabEvent(chip_id="64Q", stage="4K"))

    assert _header(payload) == "QDash event: lab.fridge_warmed"
    assert set(_texts(payload)[1:]) == {"*chip_id*\n64Q", "*stage*\n4K"}


def test_a_plugin_defined_event_falls_back_to_its_class_name() -> None:
    @dataclass(frozen=True, kw_only=True)
    class UnnamedEvent(PluginEvent):
        event_type: ClassVar[str] = ""

    payload = format_event_payload(UnnamedEvent())

    assert payload == {
        "text": "QDash event: UnnamedEvent",
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": "QDash event: UnnamedEvent"}}
        ],
    }


def test_top_level_text_escapes_user_markup() -> None:
    payload = format_event_payload(
        ForumPostCreatedEvent(title="<!channel>", author="<@U123>", content="hello")
    )

    assert payload["text"] == (
        "Forum post: &lt;!channel&gt;: &lt;@U123&gt; posted &lt;!channel&gt;"
    )
    assert "<" not in payload["text"]
    assert ">" not in payload["text"]


def _links(payload: dict[str, Any]) -> list[str]:
    return [
        element["text"]
        for block in payload["blocks"]
        if block["type"] == "context"
        for element in block["elements"]
    ]


INTERVENTION_URL = "https://qdash.example.com/agent-sessions/s-1/interventions/i-1?project=lab"


def test_an_opened_intervention_asks_for_an_expert_with_a_link() -> None:
    payload = format_event_payload(
        AgentInterventionEvent(
            project_id="lab",
            chip_id="64Q",
            intervention_id="i-1",
            session_id="s-1",
            action="opened",
            status="open",
            reason="unknown_outcome",
            summary="CheckRabi reported LOW_CONTRAST",
            question="Rerun Rabi or stop?",
            task_name="CheckRabi",
            qids=("Q00", "Q01"),
            actor="alice",
            url=INTERVENTION_URL,
        )
    )

    assert _header(payload) == "Agent needs an expert: Unknown outcome"
    assert payload["text"] == "Agent needs an expert: Unknown outcome: 64Q Q00, Q01"
    texts = _texts(payload)
    for expected in (
        "*Status*\nWaiting for an expert",
        "*Targets*\nQ00, Q01",
        "*Task*\nCheckRabi",
        "*Session*\ns-1",
        "Question:\nRerun Rabi or stop?",
    ):
        assert expected in texts
    assert _links(payload) == [f"<{INTERVENTION_URL}|Open the intervention in QDash>"]


def test_an_answered_intervention_shows_what_happened() -> None:
    payload = format_event_payload(
        AgentInterventionEvent(
            action="stop",
            status="stopped",
            reason="agent_request",
            detail="bob stopped the session.",
            actor="bob",
            url=INTERVENTION_URL,
        )
    )

    assert _header(payload) == "Expert answered: stop"
    texts = _texts(payload)
    assert "*Status*\nStopped" in texts
    assert "*By*\nbob" in texts
    assert texts[-1] == "bob stopped the session."


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "https://qdash.example.com/a|<!channel>",
        "https://qdash.example.com/a b",
        "https://qdash.example.com/" + "a" * 3000,
        "",
    ],
)
def test_an_unsafe_or_missing_link_is_left_out(url: str) -> None:
    payload = format_event_payload(AgentInterventionEvent(action="opened", url=url))

    assert _links(payload) == []


def test_intervention_text_cannot_inject_slack_markup() -> None:
    payload = format_event_payload(
        AgentInterventionEvent(action="opened", question="<!channel> <https://evil|x> & <@U1>")
    )

    assert _texts(payload)[-1] == (
        "Question:\n&lt;!channel&gt; &lt;https://evil|x&gt; &amp; &lt;@U1&gt;"
    )


def test_agent_session_events() -> None:
    url = "https://qdash.example.com/agent-sessions/s-1?project=lab"
    started = format_event_payload(
        AgentSessionEvent(
            project_id="lab",
            chip_id="64Q",
            session_id="s-1",
            action="started",
            status="active",
            actor="alice",
            created_by="alice",
            qids=("Q00",),
            url=url,
        )
    )
    expired = format_event_payload(AgentSessionEvent(session_id="s-1", action="expired"))

    assert _header(started) == "Agent session started"
    assert started["text"] == "Agent session started: 64Q Q00"
    assert "*Created by*\nalice" in _texts(started)
    assert _links(started) == [f"<{url}|Open the session in QDash>"]
    assert _header(expired) == "Agent session expired"
    assert "*By*" not in "".join(_texts(expired))


def test_execution_started_and_completed() -> None:
    started = format_event_payload(
        ExecutionStartedEvent(execution_id="e1", username="carol", backend="qubex", chip_id="64Q")
    )
    completed = format_event_payload(
        ExecutionCompletedEvent(execution_id="e1", username="carol", status="failed")
    )

    assert _header(started) == "Execution started: e1"
    assert started["text"] == "Execution started: e1: carol started e1"
    assert {"*User*\ncarol", "*Backend*\nqubex", "*Chip*\n64Q"} <= set(_texts(started))
    assert _header(completed) == "Execution failed: e1"
    assert "*Status*\nfailed" in _texts(completed)
