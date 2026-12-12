"""Repository for the Slack messages that announce forum threads."""

from typing import TypeAlias

from qdash.dbmodel.slack_forum_thread import SlackForumThreadDocument

# The stored Slack thread record this repository returns. Services name it through this alias
# so they depend on the repository's contract, not on the persistence model.
SlackForumThreadRecord: TypeAlias = SlackForumThreadDocument


class MongoSlackForumThreadRepository:
    """MongoDB implementation of the Slack forum thread repository."""

    def record(
        self,
        *,
        post_id: str,
        project_id: str,
        channel_id: str,
        message_ts: str,
    ) -> SlackForumThreadDocument:
        """Upsert the Slack message posted for a root forum post."""
        return SlackForumThreadDocument.record(
            post_id=post_id,
            project_id=project_id,
            channel_id=channel_id,
            message_ts=message_ts,
        )

    def find_by_post_id(self, post_id: str) -> SlackForumThreadDocument | None:
        """Return the Slack message recorded for a root forum post, if any."""
        return SlackForumThreadDocument.find_by_post_id(post_id)
