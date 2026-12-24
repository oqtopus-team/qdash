"""Service for in-app notifications and mentions."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from qdash.api.schemas.notification import (
    ListNotificationsResponse,
    MarkNotificationsReadResponse,
    NotificationResponse,
    UnreadNotificationCountResponse,
)
from qdash.common.utils.datetime import now
from qdash.repository.notification import (
    MongoNotificationRepository,
    NotificationFilter,
    NotificationRecord,
)
from qdash.repository.project_membership import MongoProjectMembershipRepository
from qdash.repository.user import MongoUserRepository

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.repository.user import UserRecord

MENTION_RE = re.compile(r"(?<![\w.-])@([A-Za-z0-9_.-]+)\b")
PROJECT_MENTION = "project"
RESERVED_MENTIONS = {"qdash", PROJECT_MENTION}
EXCERPT_LIMIT = 180


class NotificationService:
    """Notification CRUD and mention fan-out."""

    def __init__(
        self,
        notification_repo: MongoNotificationRepository | None = None,
        membership_repo: MongoProjectMembershipRepository | None = None,
        user_repo: MongoUserRepository | None = None,
    ) -> None:
        self._notifications = notification_repo or MongoNotificationRepository()
        self._memberships = membership_repo or MongoProjectMembershipRepository()
        self._users = user_repo or MongoUserRepository()

    @staticmethod
    def extract_mentions(content: str) -> list[str]:
        """Extract unique non-reserved usernames from Markdown text."""
        usernames: list[str] = []
        seen: set[str] = set()
        for match in MENTION_RE.finditer(content):
            username = match.group(1)
            key = username.lower()
            if key in RESERVED_MENTIONS or key in seen:
                continue
            seen.add(key)
            usernames.append(username)
        return usernames

    @staticmethod
    def has_project_mention(content: str) -> bool:
        """Return true when content includes the project-wide mention."""
        return any(
            match.group(1).lower() == PROJECT_MENTION for match in MENTION_RE.finditer(content)
        )

    @staticmethod
    def _excerpt(content: str) -> str:
        compact = " ".join(content.split())
        if len(compact) <= EXCERPT_LIMIT:
            return compact
        return compact[: EXCERPT_LIMIT - 1].rstrip() + "..."

    @staticmethod
    def _to_response(doc: NotificationRecord) -> NotificationResponse:
        return NotificationResponse(
            id=str(doc.id),
            project_id=doc.project_id,
            recipient_user_id=doc.recipient_user_id,
            recipient_username=doc.recipient_username,
            actor_user_id=doc.actor_user_id,
            actor_username=doc.actor_username,
            kind=doc.kind,
            source_type=doc.source_type,
            source_id=doc.source_id,
            target_url=doc.target_url,
            title=doc.title,
            excerpt=doc.excerpt,
            read_at=doc.read_at,
            created_at=doc.created_at,
        )

    def _active_project_recipients(
        self, project_id: str, usernames: Iterable[str], actor_username: str
    ) -> list[UserRecord]:
        requested = {u for u in usernames if u != actor_username}
        if not requested:
            return []

        memberships = self._memberships.find(
            {"project_id": project_id, "status": "active", "username": {"$in": list(requested)}}
        )
        active_usernames = {m.username for m in memberships}
        if not active_usernames:
            return []

        users = self._users.find(
            {"username": {"$in": list(active_usernames)}, "disabled": {"$ne": True}}
        )
        return sorted(users, key=lambda u: u.username)

    def _active_project_members(self, project_id: str, actor_username: str) -> list[UserRecord]:
        memberships = self._memberships.find(
            {"project_id": project_id, "status": "active", "username": {"$ne": actor_username}}
        )
        active_usernames = {m.username for m in memberships}
        if not active_usernames:
            return []

        users = self._users.find(
            {"username": {"$in": list(active_usernames)}, "disabled": {"$ne": True}}
        )
        return sorted(users, key=lambda u: u.username)

    def _mentioned_project_recipients(
        self, project_id: str, content: str, actor_username: str
    ) -> list[UserRecord]:
        recipients = {
            user.username: user
            for user in self._active_project_recipients(
                project_id, self.extract_mentions(content), actor_username
            )
        }
        if self.has_project_mention(content):
            recipients.update(
                {
                    user.username: user
                    for user in self._active_project_members(project_id, actor_username)
                }
            )
        return sorted(recipients.values(), key=lambda u: u.username)

    def create_notification(
        self,
        *,
        project_id: str,
        recipient_username: str,
        actor_username: str,
        kind: str,
        source_type: str,
        source_id: str,
        target_url: str,
        title: str,
        excerpt: str,
        dedupe_key: str,
    ) -> NotificationRecord | None:
        """Create a notification unless an equivalent one already exists."""
        doc = NotificationRecord(
            project_id=project_id,
            recipient_user_id=self._users.user_id_for_username(recipient_username),
            recipient_username=recipient_username,
            actor_user_id=self._users.user_id_for_username(actor_username),
            actor_username=actor_username,
            kind=kind,
            source_type=source_type,
            source_id=source_id,
            target_url=target_url,
            title=title,
            excerpt=self._excerpt(excerpt),
            dedupe_key=dedupe_key,
        )
        if not self._notifications.insert_unless_duplicate(doc):
            return None
        return doc

    def notify_note_mentions(
        self,
        *,
        project_id: str,
        note_event_id: str,
        actor_username: str,
        content: str,
        target_url: str,
        title: str,
    ) -> None:
        """Create mention notifications for a note event."""
        recipients = self._mentioned_project_recipients(project_id, content, actor_username)
        for recipient in recipients:
            self.create_notification(
                project_id=project_id,
                recipient_username=recipient.username,
                actor_username=actor_username,
                kind="note_mention",
                source_type="note_event",
                source_id=note_event_id,
                target_url=target_url,
                title=title,
                excerpt=content,
                dedupe_key=f"mention:note_event:{note_event_id}:{recipient.user_id or recipient.username}",
            )

    def notify_forum_event(
        self,
        *,
        project_id: str,
        post_id: str,
        root_post_id: str,
        actor_username: str,
        content: str,
        title: str,
        parent_author: str | None = None,
    ) -> None:
        """Create mention and reply notifications for a forum thread."""
        target_url = f"/forum/{root_post_id}"
        mentioned = self._mentioned_project_recipients(project_id, content, actor_username)

        for recipient in mentioned:
            self.create_notification(
                project_id=project_id,
                recipient_username=recipient.username,
                actor_username=actor_username,
                kind="forum_mention",
                source_type="forum_post",
                source_id=post_id,
                target_url=target_url,
                title=f"{actor_username} mentioned you in {title}",
                excerpt=content,
                dedupe_key=f"mention:forum_post:{post_id}:{recipient.user_id or recipient.username}",
            )

        mentioned_usernames = {recipient.username for recipient in mentioned}
        if (
            parent_author is not None
            and parent_author != ""
            and parent_author != actor_username
            and parent_author not in mentioned_usernames
        ):
            self.create_notification(
                project_id=project_id,
                recipient_username=parent_author,
                actor_username=actor_username,
                kind="forum_reply",
                source_type="forum_post",
                source_id=post_id,
                target_url=target_url,
                title=f"{actor_username} replied to {title}",
                excerpt=content,
                dedupe_key=f"forum_reply:{post_id}:{parent_author}",
            )

    def list_notifications(
        self,
        *,
        username: str,
        project_id: str | None,
        unread_only: bool,
        skip: int,
        limit: int,
    ) -> ListNotificationsResponse:
        """List notifications for a user."""
        recipient_user_id = self._users.user_id_for_username(username) or ""
        selection = NotificationFilter(
            recipient_user_id=recipient_user_id, project_id=project_id, unread_only=unread_only
        )
        unread = NotificationFilter(
            recipient_user_id=recipient_user_id, project_id=project_id, unread_only=True
        )

        total = self._notifications.count(selection)
        unread_count = self._notifications.count(unread)
        docs = self._notifications.list_page(selection, skip=skip, limit=limit)
        return ListNotificationsResponse(
            notifications=[self._to_response(doc) for doc in docs],
            total=total,
            unread_count=unread_count,
            skip=skip,
            limit=limit,
        )

    def unread_count(
        self, *, username: str, project_id: str | None
    ) -> UnreadNotificationCountResponse:
        """Return unread notification count for a user."""
        unread = NotificationFilter(
            recipient_user_id=self._users.user_id_for_username(username) or "",
            project_id=project_id,
            unread_only=True,
        )
        return UnreadNotificationCountResponse(unread_count=self._notifications.count(unread))

    def mark_read(self, *, notification_id: str, username: str) -> NotificationResponse:
        """Mark one notification as read."""
        doc = self._notifications.find_for_recipient(
            notification_id, self._users.user_id_for_username(username) or ""
        )
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found"
            )
        if doc.read_at is None:
            doc.read_at = now()
            self._notifications.save(doc)
        return self._to_response(doc)

    def mark_all_read(
        self, *, username: str, project_id: str | None
    ) -> MarkNotificationsReadResponse:
        """Mark all matching notifications as read."""
        selection = NotificationFilter(
            recipient_user_id=self._users.user_id_for_username(username) or "",
            project_id=project_id,
        )
        return MarkNotificationsReadResponse(
            updated=self._notifications.mark_read(selection, now())
        )
