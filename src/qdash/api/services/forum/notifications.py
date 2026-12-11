"""In-app, Slack, and plugin hook notifications for Forum activity."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.api.services.forum.queries import find_live_post
from qdash.common.plugins import emit_event
from qdash.plugin_sdk import (
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    PluginEvent,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import BackgroundTasks

    from qdash.api.services.notification_service import NotificationService
    from qdash.api.services.slack_notification_service import SlackNotificationService
    from qdash.repository.forum import ForumPostRecord

logger = logging.getLogger(__name__)


def _run_now_or_later(
    background_tasks: BackgroundTasks | None,
    func: Callable[..., object],
    **kwargs: Any,
) -> None:
    """Run *func* after the response when background tasks are available, else inline."""
    if background_tasks is not None:
        background_tasks.add_task(func, **kwargs)
    else:
        func(**kwargs)


class ForumNotifier:
    """Send the notifications of Forum writes; either channel may be absent."""

    def __init__(
        self,
        notification_service: NotificationService | None,
        slack_notification_service: SlackNotificationService | None,
    ) -> None:
        """Initialize with the optional in-app and Slack notification services."""
        self._notifications = notification_service
        self._slack = slack_notification_service

    def post_created(
        self,
        *,
        doc: ForumPostRecord,
        root_doc: ForumPostRecord | None,
        actor_username: str,
        background_tasks: BackgroundTasks | None,
    ) -> None:
        """Notify about a new thread (*root_doc* None) or a new reply to *root_doc*."""
        root_post = root_doc or doc
        self._forum_event(
            doc=doc,
            root_post_id=str(root_post.id),
            actor_username=actor_username,
            title=root_post.title,
            parent_author=root_doc.username if root_doc is not None else None,
        )
        event: PluginEvent
        if root_doc is None:
            event = ForumPostCreatedEvent(
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                post_id=str(doc.id),
                title=doc.title or "",
                content=doc.content,
                author=actor_username,
                category=doc.category,
                target=doc.target_id,
            )
        else:
            event = ForumReplyCreatedEvent(
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                post_id=str(doc.id),
                thread_id=str(root_doc.id),
                title=root_doc.title or "",
                content=doc.content,
                author=actor_username,
                category=root_doc.category,
                target=doc.target_id,
            )
        # Plugin hooks are fail-open; run them after the response like the Slack calls.
        _run_now_or_later(background_tasks, emit_event, event=event)
        if self._slack is None:
            return
        if root_doc is None:
            _run_now_or_later(
                background_tasks,
                self._slack.notify_forum_post,
                post=doc,
                actor_username=actor_username,
            )
        else:
            _run_now_or_later(
                background_tasks,
                self._slack.notify_forum_reply,
                reply_post=doc,
                root_post_id=doc.parent_id or str(root_doc.id),
                actor_username=actor_username,
            )

    def post_updated(self, *, doc: ForumPostRecord, actor_username: str) -> None:
        """Notify mentions in an edited post, addressed to its thread."""
        if not self._notifications:
            return
        root_post_id = str(doc.id)
        root_title = doc.title
        if doc.parent_id is not None:
            root_doc = find_live_post(doc.project_id, doc.parent_id)
            if root_doc is not None:
                root_post_id = str(root_doc.id)
                root_title = root_doc.title
        self._forum_event(
            doc=doc,
            root_post_id=root_post_id,
            actor_username=actor_username,
            title=root_title,
            parent_author=None,
        )

    def ai_reply_saved(
        self, *, doc: ForumPostRecord, root_post_id: str, actor_username: str
    ) -> None:
        """Post an assistant reply to Slack."""
        if self._slack is not None:
            self._slack.notify_forum_reply(
                reply_post=doc,
                root_post_id=root_post_id,
                actor_username=actor_username,
            )

    def status_changed(
        self,
        *,
        doc: ForumPostRecord,
        actor_username: str,
        background_tasks: BackgroundTasks | None,
    ) -> None:
        """Notify Slack and plugin hooks that a thread's status changed to ``doc.status``."""
        _run_now_or_later(
            background_tasks,
            emit_event,
            event=ForumStatusChangedEvent(
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                post_id=str(doc.id),
                title=doc.title or "",
                status=doc.status,
                username=actor_username,
            ),
        )
        if self._slack is not None:
            _run_now_or_later(
                background_tasks,
                self._slack.notify_forum_status_change,
                post=doc,
                actor_username=actor_username,
                status=doc.status,
            )

    def _forum_event(
        self,
        *,
        doc: ForumPostRecord,
        root_post_id: str,
        actor_username: str,
        title: str | None,
        parent_author: str | None,
    ) -> None:
        """Create in-app notifications for a post; a failure never fails the write."""
        if not self._notifications:
            return
        try:
            self._notifications.notify_forum_event(
                project_id=doc.project_id,
                post_id=str(doc.id),
                root_post_id=root_post_id,
                actor_username=actor_username,
                content=doc.content,
                title=title or "Forum thread",
                parent_author=parent_author,
            )
        except Exception:
            logger.exception("Failed to create forum notifications for post %s", doc.id)
