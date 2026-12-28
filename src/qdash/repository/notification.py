"""In-app notification repository implementation."""

from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.workspace.notification import NotificationDocument

# The stored notification this repository returns and accepts. Services name it through this
# alias so they depend on the repository's contract, not on the persistence model.
NotificationRecord: TypeAlias = NotificationDocument


@dataclass(frozen=True, slots=True)
class NotificationFilter:
    """Which of a recipient's notifications a query matches.

    An empty or missing ``project_id`` matches every project.
    """

    recipient_user_id: str
    project_id: str | None = None
    unread_only: bool = False

    def to_query(self) -> dict[str, object]:
        """Return the MongoDB filter for this selection."""
        query: dict[str, object] = {"recipient_user_id": self.recipient_user_id}
        if self.project_id is not None and self.project_id != "":
            query["project_id"] = self.project_id
        if self.unread_only:
            query["read_at"] = None
        return query


class MongoNotificationRepository:
    """MongoDB implementation of the notification repository."""

    def insert_unless_duplicate(self, notification: NotificationDocument) -> bool:
        """Insert a notification; return False when its dedupe key already exists."""
        try:
            notification.insert()
        except DuplicateKeyError:
            return False
        return True

    def count(self, selection: NotificationFilter) -> int:
        """Count the notifications a filter matches."""
        return NotificationDocument.find(selection.to_query()).count()

    def list_page(
        self, selection: NotificationFilter, *, skip: int, limit: int
    ) -> list[NotificationDocument]:
        """List the notifications a filter matches, newest first, one page at a time."""
        return (
            NotificationDocument.find(selection.to_query())
            .sort("-created_at")
            .skip(skip)
            .limit(limit)
            .to_list()
        )

    def find_for_recipient(
        self, notification_id: str, recipient_user_id: str
    ) -> NotificationDocument | None:
        """Return the notification only when it is addressed to the recipient.

        Raises ``bson.errors.InvalidId`` when ``notification_id`` is not an ObjectId.
        """
        return NotificationDocument.find_one(
            {"_id": ObjectId(notification_id), "recipient_user_id": recipient_user_id}
        ).run()

    def save(self, notification: NotificationDocument) -> None:
        """Save (update) an existing notification."""
        notification.save()

    def mark_read(self, selection: NotificationFilter, read_at: datetime) -> int:
        """Mark every unread notification the filter matches as read; return how many."""
        query = {**selection.to_query(), "read_at": None}
        result = NotificationDocument.find(query).update_many({"$set": {"read_at": read_at}}).run()
        return int(getattr(result, "modified_count", 0))
