"""Document model for user notifications."""

from datetime import datetime
from typing import Annotated, ClassVar, Literal

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import Document

NotificationKind = Literal["mention", "note_mention", "forum_mention", "forum_reply"]
NotificationSourceType = Literal["note_event", "forum_post"]


class NotificationDocument(Document):
    """In-app notification addressed to a single user."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    recipient_user_id: Annotated[str | None, Field(default=None, description="Recipient user ID")]
    recipient_username: Annotated[str, Field(description="Recipient username snapshot")]
    actor_user_id: Annotated[str | None, Field(default=None, description="Actor user ID")]
    actor_username: Annotated[str, Field(description="Actor username snapshot")]
    kind: Annotated[str, Field(description="mention | note_mention | forum_*")]
    source_type: Annotated[str, Field(description="note_event | forum_post")]
    source_id: Annotated[str, Field(description="Source document identifier")]
    target_url: Annotated[str, Field(description="Frontend URL to open from the inbox")]
    title: Annotated[str, Field(description="Notification title")]
    excerpt: Annotated[str, Field(default="", description="Short body preview")]
    dedupe_key: Annotated[str, Field(description="Stable key to prevent duplicate notifications")]
    read_at: Annotated[
        datetime | None, Field(default=None, description="When the recipient read it")
    ]
    created_at: Annotated[
        datetime, Field(default_factory=now, description="When this notification was made")
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "notification"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("recipient_user_id", ASCENDING),
                    ("project_id", ASCENDING),
                    ("created_at", DESCENDING),
                ],
                name="recipient_user_id_project_created_idx",
            ),
            IndexModel(
                [
                    ("recipient_user_id", ASCENDING),
                    ("read_at", ASCENDING),
                    ("created_at", DESCENDING),
                ],
                name="recipient_user_id_read_created_idx",
            ),
            IndexModel(
                [
                    ("recipient_username", ASCENDING),
                    ("project_id", ASCENDING),
                    ("created_at", DESCENDING),
                ],
                name="recipient_project_created_idx",
            ),
            IndexModel(
                [
                    ("recipient_username", ASCENDING),
                    ("read_at", ASCENDING),
                    ("created_at", DESCENDING),
                ],
                name="recipient_read_created_idx",
            ),
            IndexModel([("dedupe_key", ASCENDING)], unique=True, name="dedupe_key_unique_idx"),
        ]
