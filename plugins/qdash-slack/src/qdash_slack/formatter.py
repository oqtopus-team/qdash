"""Build Slack messages from QDash lifecycle events.

Each message has a plain ``text`` fallback, which Slack shows in notifications, and Block Kit
``blocks``. Values that come from users or task output are escaped, so a Forum post cannot
mention ``@channel`` or forge a link, and long values are trimmed below Slack's block limits.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any, Final

from qdash.plugin_sdk import (
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    ParametersUpdatedEvent,
    PluginEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)

__all__ = ["MAX_FIELD_CHARS", "MAX_SECTION_CHARS", "format_event_payload", "trim"]

MAX_SECTION_CHARS: Final = 2900
"""Longest section text: Slack rejects a section whose text exceeds 3000 characters."""

MAX_FIELD_CHARS: Final = 1900
"""Longest field text: Slack rejects a section field over 2000 characters."""

MAX_HEADER_CHARS: Final = 150
"""Longest header text Slack accepts."""

_ELLIPSIS: Final = "…"


def trim(text: str, limit: int) -> str:
    """Return ``text`` cut to at most ``limit`` characters, ending in an ellipsis when cut."""
    if len(text) <= limit:
        return text
    return text[: max(limit - len(_ELLIPSIS), 0)] + _ELLIPSIS


def _escape(text: str) -> str:
    """Escape the characters Slack treats as markup in ``mrkdwn`` text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _field(label: str, value: str) -> dict[str, str]:
    return {"type": "mrkdwn", "text": trim(f"*{label}*\n{_escape(value)}", MAX_FIELD_CHARS)}


def _message(
    title: str, summary: str, details: list[tuple[str, str]], body: str = ""
) -> dict[str, Any]:
    """Assemble a message: a header, the non-empty ``details`` as fields, and ``body``."""
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": trim(title, MAX_HEADER_CHARS)},
        }
    ]
    shown = [_field(label, value) for label, value in details if value]
    # A section holds at most ten fields.
    blocks.extend(
        {"type": "section", "fields": shown[start : start + 10]}
        for start in range(0, len(shown), 10)
    )
    if body:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": trim(_escape(body), MAX_SECTION_CHARS)},
            }
        )
    return {
        # Slack renders the top-level text as mrkdwn too, so it is escaped like the blocks.
        "text": trim(_escape(f"{title}: {summary}" if summary else title), MAX_SECTION_CHARS),
        "blocks": blocks,
    }


def _scope(event: PluginEvent) -> list[tuple[str, str]]:
    return [("Chip", event.chip_id or ""), ("Project", event.project_id or "")]


def _task_completed(event: TaskCompletedEvent) -> dict[str, Any]:
    return _message(
        f"Task completed: {event.task_name}",
        f"{event.task_name} on {event.qid}",
        [
            ("Task", event.task_name),
            ("Target", event.qid),
            ("Status", event.status),
            ("Backend", event.backend),
            ("Execution", event.execution_id),
            *_scope(event),
        ],
    )


def _task_failed(event: TaskFailedEvent) -> dict[str, Any]:
    return _message(
        f"Task failed: {event.task_name}",
        f"{event.task_name} on {event.qid}",
        [
            ("Task", event.task_name),
            ("Target", event.qid),
            ("Backend", event.backend),
            ("Execution", event.execution_id),
            *_scope(event),
        ],
        f"Error:\n{event.error}" if event.error else "",
    )


def _parameters_updated(event: ParametersUpdatedEvent) -> dict[str, Any]:
    return _message(
        f"Parameters updated: {event.qid}",
        ", ".join(event.parameter_names),
        [
            ("Target", event.qid),
            ("Parameters", ", ".join(event.parameter_names)),
            ("Source", event.source),
            ("User", event.username),
            *_scope(event),
        ],
    )


def _forum_post_created(event: ForumPostCreatedEvent) -> dict[str, Any]:
    title = event.title or "Forum thread"
    return _message(
        f"Forum post: {title}",
        f"{event.author} posted {title}" if event.author else title,
        [
            ("Author", event.author),
            ("Category", event.category),
            ("Target", event.target or ""),
            *_scope(event),
        ],
        event.content,
    )


def _forum_reply_created(event: ForumReplyCreatedEvent) -> dict[str, Any]:
    title = event.title or "Forum thread"
    return _message(
        f"Forum reply: {title}",
        f"{event.author} replied to {title}" if event.author else title,
        [
            ("Author", event.author),
            ("Category", event.category),
            ("Target", event.target or ""),
            *_scope(event),
        ],
        event.content,
    )


def _forum_status_changed(event: ForumStatusChangedEvent) -> dict[str, Any]:
    title = event.title or "Forum thread"
    return _message(
        f"Forum thread {event.status}: {title}",
        f"{event.username} marked {title} {event.status}" if event.username else title,
        [("Status", event.status), ("User", event.username), *_scope(event)],
    )


def _generic(event: PluginEvent) -> dict[str, Any]:
    event_type = type(event).event_type or type(event).__name__
    details = [
        (item.name, str(value))
        for item in fields(event)
        if (value := getattr(event, item.name)) not in (None, "", ())
    ]
    return _message(f"QDash event: {event_type}", "", details)


def format_event_payload(event: PluginEvent) -> dict[str, Any]:
    """Return the Slack message for ``event`` as ``{"text": ..., "blocks": [...]}``.

    Events the plugin has no layout for are rendered as a list of their non-empty fields.
    """
    if isinstance(event, TaskFailedEvent):
        return _task_failed(event)
    if isinstance(event, TaskCompletedEvent):
        return _task_completed(event)
    if isinstance(event, ParametersUpdatedEvent):
        return _parameters_updated(event)
    if isinstance(event, ForumPostCreatedEvent):
        return _forum_post_created(event)
    if isinstance(event, ForumReplyCreatedEvent):
        return _forum_reply_created(event)
    if isinstance(event, ForumStatusChangedEvent):
        return _forum_status_changed(event)
    return _generic(event)
