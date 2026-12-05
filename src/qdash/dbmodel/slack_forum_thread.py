"""Document model for Slack forum thread message tracking."""

from __future__ import annotations

from typing import Annotated, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel, ReturnDocument

from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class SlackForumThreadDocument(Document):
    """Tracks the Slack message sent for a root forum thread."""

    post_id: Annotated[
        str, Field(description="Forum root post ID (string representation of ObjectId)")
    ]
    project_id: Annotated[str, Field(description="Project ID the forum post belongs to")]
    channel_id: Annotated[str, Field(description="Slack channel ID where the message was posted")]
    message_ts: Annotated[
        str, Field(description="Slack message timestamp (used as thread_ts for replies)")
    ]
    system_info: Annotated[
        SystemInfoModel, Field(default_factory=SystemInfoModel, description="System timestamps")
    ]

    class Settings:
        """Mongo collection metadata."""

        name = "slack_forum_thread"
        indexes: ClassVar = [
            IndexModel(
                [("post_id", ASCENDING)], unique=True, name="slack_forum_thread_post_id_unique_idx"
            ),
        ]

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def record(
        cls,
        *,
        post_id: str,
        project_id: str,
        channel_id: str,
        message_ts: str,
    ) -> SlackForumThreadDocument:
        """Upsert a Slack thread record for a forum post."""
        # Raw pymongo bypasses the ODM encoding, so system_info must be written
        # explicitly; datetimes are stored as BSON dates, matching a normal insert.
        timestamp = now()
        raw = cls.get_motor_collection().find_one_and_update(
            {"post_id": post_id},
            {
                "$set": {
                    "project_id": project_id,
                    "channel_id": channel_id,
                    "message_ts": message_ts,
                    "system_info.updated_at": timestamp,
                },
                "$setOnInsert": {
                    "post_id": post_id,
                    "system_info.created_at": timestamp,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return cast("SlackForumThreadDocument", cls.model_validate(raw))

    @classmethod
    def find_by_post_id(cls, post_id: str) -> SlackForumThreadDocument | None:
        """Find a Slack thread record by forum post ID."""
        return cast("SlackForumThreadDocument | None", cls.find_one({"post_id": post_id}).run())
