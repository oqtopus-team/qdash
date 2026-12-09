"""Repository for the per-user Agent chat sessions the API services read and create.

The chat message and steer models are the embedded shapes a session stores; services build
and read them through this module so they depend on the repository's contract, not on the
persistence model.
"""

from typing import TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.agent_chat_session import (
    AgentChatMessage,
    AgentChatSessionDocument,
    AgentChatSteer,
)

# The stored chat session this repository returns.
AgentChatSessionRecord: TypeAlias = AgentChatSessionDocument


class MongoAgentChatSessionRepository:
    """Find and create a user's chat sessions."""

    def find(self, username: str, session_id: str) -> AgentChatSessionDocument | None:
        """The user's chat session with this ID, or None."""
        return AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id}
        ).run()

    def insert_if_absent(self, *, username: str, session_id: str, title: str) -> bool:
        """Create an empty chat session; False when one with this ID was stored first."""
        try:
            AgentChatSessionDocument(username=username, session_id=session_id, title=title).insert()
        except DuplicateKeyError:
            return False
        return True


__all__ = [
    "AgentChatMessage",
    "AgentChatSessionRecord",
    "AgentChatSteer",
    "MongoAgentChatSessionRepository",
]
