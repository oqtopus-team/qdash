"""Slack messages built from each event type."""

from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from qdash.plugin_sdk import (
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


def test_task_failed_shows_the_error() -> None:
    payload = format_event_payload(
        TaskFailedEvent(task_name="CheckT1", qid="3", error="fit did not converge")
    )

    assert _header(payload) == "Task failed: CheckT1"
    assert "Error:\nfit did not converge" in _texts(payload)
    assert "*Chip*\n" not in "".join(_texts(payload))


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
        TaskFailedEvent(task_name="T" * 500, qid="Q" * 5000, error="e" * 10_000)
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
    payload = format_event_payload(
        ExecutionStartedEvent(execution_id="e1", username="carol", chip_id="64Q")
    )

    assert _header(payload) == "QDash event: execution.started"
    assert set(_texts(payload)[1:]) == {
        "*chip_id*\n64Q",
        "*execution_id*\ne1",
        "*username*\ncarol",
    }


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
