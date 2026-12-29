"""Build Slack messages from QDash lifecycle events.

Each message has a plain ``text`` fallback, which Slack shows in notifications, and Block Kit
``blocks``. Values that come from users or task output are escaped, so a Forum post cannot
mention ``@channel`` or forge a link, and long values are trimmed below Slack's block limits.
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any, Final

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

__all__ = [
    "INTERVENTION_STATUS_LABELS",
    "MAX_FIELD_CHARS",
    "MAX_SECTION_CHARS",
    "MAX_URL_CHARS",
    "REASON_LABELS",
    "format_event_payload",
    "trim",
]

MAX_SECTION_CHARS: Final = 2900
"""Longest section text: Slack rejects a section whose text exceeds 3000 characters."""

MAX_FIELD_CHARS: Final = 1900
"""Longest field text: Slack rejects a section field over 2000 characters."""

MAX_HEADER_CHARS: Final = 150
"""Longest header text Slack accepts."""

_ELLIPSIS: Final = "…"

MAX_URL_CHARS: Final = 2000
"""Longest QDash link rendered; a longer one is left out rather than cut into a wrong link."""

# Intervention reasons and statuses as the QDash UI labels them
# (ui/src/features/agent-session/interventionLabels.ts).
REASON_LABELS: Final[dict[str, str]] = {
    "unknown_outcome": "Unknown outcome",
    "recovery_exhausted": "Recovery exhausted",
    "evaluation_failed": "Evaluation failed",
    "platform_error": "Platform or hardware error",
    "policy_limit": "Session limit",
    "agent_request": "Agent request",
}
INTERVENTION_STATUS_LABELS: Final[dict[str, str]] = {
    "open": "Waiting for an expert",
    "responding": "Waiting for an expert",
    "resume_authorized": "Resume authorized",
    "resumed": "Resumed",
    "stopped": "Stopped",
    "discarded": "Discarded",
}
_INTERVENTION_TITLES: Final[dict[str, str]] = {
    "resume": "Expert answered: resume",
    "stop": "Expert answered: stop",
    "resumed": "Runner resumed the plan",
    "resume_outcome": "Resumed plan ended",
    "closed": "Intervention closed",
}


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


def _link(url: str, label: str) -> str:
    """A Slack ``mrkdwn`` link to a QDash page, or "" when ``url`` is not a plain web URL.

    The URL comes from QDash, but a character Slack reads as link syntax would let it end
    the link early, so such a URL is left out rather than escaped into a different target.
    """
    if not url.startswith(("https://", "http://")) or len(url) > MAX_URL_CHARS:
        return ""
    if any(char in url for char in "<>|") or any(char.isspace() for char in url):
        return ""
    return f"<{url.replace('&', '&amp;')}|{_escape(label)}>"


def _message(
    title: str,
    summary: str,
    details: list[tuple[str, str]],
    body: str = "",
    *,
    link: str = "",
) -> dict[str, Any]:
    """Assemble a message: a header, the non-empty ``details`` as fields, ``body``, and a
    ``link`` built by :func:`_link`."""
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
    if link:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": link}]})
    return {
        # Slack renders the top-level text as mrkdwn too, so it is escaped like the blocks.
        "text": trim(_escape(f"{title}: {summary}" if summary else title), MAX_SECTION_CHARS),
        "blocks": blocks,
    }


def _scope(event: PluginEvent) -> list[tuple[str, str]]:
    return [("Chip", event.chip_id or ""), ("Project", event.project_id or "")]


def _execution_started(event: ExecutionStartedEvent) -> dict[str, Any]:
    return _message(
        f"Execution started: {event.execution_id}",
        f"{event.username} started {event.execution_id}" if event.username else "",
        [
            ("Execution", event.execution_id),
            ("User", event.username),
            ("Backend", event.backend),
            *_scope(event),
        ],
    )


def _execution_completed(event: ExecutionCompletedEvent) -> dict[str, Any]:
    status = event.status or "finished"
    return _message(
        f"Execution {status}: {event.execution_id}",
        f"{event.execution_id} by {event.username}" if event.username else "",
        [
            ("Execution", event.execution_id),
            ("Status", status),
            ("User", event.username),
            ("Backend", event.backend),
            *_scope(event),
        ],
    )


def _agent_intervention(event: AgentInterventionEvent) -> dict[str, Any]:
    reason = REASON_LABELS.get(event.reason, event.reason)
    targets = ", ".join(event.qids)
    if event.action == "opened":
        title = f"Agent needs an expert: {reason}" if reason else "Agent needs an expert"
        body = f"Question:\n{event.question}" if event.question else ""
    else:
        title = _INTERVENTION_TITLES.get(event.action, f"Agent intervention {event.action}")
        body = event.detail
    return _message(
        title,
        f"{event.chip_id or ''} {targets}".strip(),
        [
            ("Status", INTERVENTION_STATUS_LABELS.get(event.status, event.status)),
            ("Reason", reason),
            ("Targets", targets),
            ("Task", event.task_name or ""),
            ("By", event.actor),
            ("Session", event.session_id),
            *_scope(event),
        ],
        body,
        link=_link(event.url, "Open the intervention in QDash"),
    )


def _agent_session(event: AgentSessionEvent) -> dict[str, Any]:
    targets = ", ".join(event.qids)
    return _message(
        f"Agent session {event.action}",
        f"{event.chip_id or ''} {targets}".strip(),
        [
            ("Targets", targets),
            ("Created by", event.created_by),
            ("By", event.actor),
            ("Session", event.session_id),
            *_scope(event),
        ],
        link=_link(event.url, "Open the session in QDash"),
    )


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


def _task_failed(event: TaskFailedEvent, *, include_error_details: bool) -> dict[str, Any]:
    # The error text is task output and can carry a credential or private data, so it is
    # posted only when the deployment opts in.
    if include_error_details:
        body = f"Error:\n{event.error}" if event.error else ""
    else:
        body = "The task failed. Open the execution in QDash for the error details."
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
        body,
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
        link=_link(event.url, "Open the thread in QDash"),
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
        link=_link(event.url, "Open the thread in QDash"),
    )


def _forum_status_changed(event: ForumStatusChangedEvent) -> dict[str, Any]:
    title = event.title or "Forum thread"
    return _message(
        f"Forum thread {event.status}: {title}",
        f"{event.username} marked {title} {event.status}" if event.username else title,
        [("Status", event.status), ("User", event.username), *_scope(event)],
        link=_link(event.url, "Open the thread in QDash"),
    )


def _generic(event: PluginEvent) -> dict[str, Any]:
    event_type = type(event).event_type or type(event).__name__
    details = [
        (item.name, str(value))
        for item in fields(event)
        if (value := getattr(event, item.name)) not in (None, "", ())
    ]
    return _message(f"QDash event: {event_type}", "", details)


def format_event_payload(
    event: PluginEvent, *, include_error_details: bool = False
) -> dict[str, Any]:
    """Return the Slack message for ``event`` as ``{"text": ..., "blocks": [...]}``.

    Events the plugin has no layout for are rendered as a list of their non-empty fields.
    A ``task.failed`` message quotes the task's error only with ``include_error_details``.
    """
    if isinstance(event, AgentInterventionEvent):
        return _agent_intervention(event)
    if isinstance(event, AgentSessionEvent):
        return _agent_session(event)
    if isinstance(event, ExecutionStartedEvent):
        return _execution_started(event)
    if isinstance(event, ExecutionCompletedEvent):
        return _execution_completed(event)
    if isinstance(event, TaskFailedEvent):
        return _task_failed(event, include_error_details=include_error_details)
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
