"""In-app notifications and plugin hook events for Forum activity.

External channels such as Slack subscribe to the Forum events through plugin hooks
(``qdash.plugins``); QDash itself sends only the in-app notifications.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from qdash.api.services.forum.queries import find_live_post
from qdash.common.plugins import emit_event
from qdash.config import get_settings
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
    from qdash.repository.forum import ForumPostRecord

logger = logging.getLogger(__name__)


def _thread_url(thread: ForumPostRecord) -> str:
    """Link every Forum event to its root thread in the owning project."""
    path = quote(str(thread.id), safe="")
    project = quote(thread.project_id, safe="")
    return f"{get_settings().public_url}/forum/{path}?project={project}"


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
    """Send the in-app notifications and plugin events of Forum writes."""

    def __init__(self, notification_service: NotificationService | None) -> None:
        """Initialize with the optional in-app notification service."""
        self._notifications = notification_service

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
                url=_thread_url(doc),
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
                url=_thread_url(root_doc),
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
        # Plugin hooks are fail-open; run them after the response.
        _run_now_or_later(background_tasks, emit_event, event=event)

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

    def ai_reply_saved(self, *, doc: ForumPostRecord) -> None:
        """Tell plugin hooks that the ``@qdash`` assistant replied in a thread."""
        if doc.parent_id is None:
            return
        root_doc = find_live_post(doc.project_id, doc.parent_id)
        if root_doc is None:
            return
        emit_event(
            ForumReplyCreatedEvent(
                url=_thread_url(root_doc),
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                post_id=str(doc.id),
                thread_id=str(root_doc.id),
                title=root_doc.title or "",
                content=doc.content,
                author=doc.username,
                category=root_doc.category,
                target=doc.target_id,
            )
        )

    def status_changed(
        self,
        *,
        doc: ForumPostRecord,
        actor_username: str,
        background_tasks: BackgroundTasks | None,
    ) -> None:
        """Tell plugin hooks that a thread's status changed to ``doc.status``."""
        _run_now_or_later(
            background_tasks,
            emit_event,
            event=ForumStatusChangedEvent(
                url=_thread_url(doc),
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                post_id=str(doc.id),
                title=doc.title or "",
                status=doc.status,
                username=actor_username,
            ),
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
