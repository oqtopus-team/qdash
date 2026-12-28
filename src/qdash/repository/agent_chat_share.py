"""Repository for the read-only chat snapshots shared with a project.

A snapshot is unique per project, owner and source chat. The block and message models are
the embedded shapes a snapshot stores; services build them through this module so they
depend on the repository's contract, not on the persistence model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.workspace.agent_chat_share import (
    AgentChatShareBlock,
    AgentChatShareDocument,
    AgentChatShareMessage,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

# The stored snapshot this repository returns.
AgentChatShareRecord: TypeAlias = AgentChatShareDocument


def _of_chat(project_id: str, username: str, session_id: str) -> dict[str, Any]:
    return {"project_id": project_id, "owner_username": username, "source_session_id": session_id}


class MongoAgentChatShareRepository:
    """Find, store and remove the snapshots of users' chats."""

    def find_for_chat(
        self, project_id: str, username: str, session_id: str
    ) -> AgentChatShareDocument | None:
        """The project's snapshot of the user's chat, or None."""
        return AgentChatShareDocument.find_one(_of_chat(project_id, username, session_id)).run()

    def find(self, share_id: str, *, project_id: str) -> AgentChatShareDocument | None:
        """The snapshot with this ID when it is shared with ``project_id``."""
        return AgentChatShareDocument.find_one(
            {"share_id": share_id, "project_id": project_id}
        ).run()

    def insert(self, record: AgentChatShareRecord) -> bool:
        """Store a new snapshot; False when one of the same chat in the project came first."""
        try:
            record.insert()
        except DuplicateKeyError:
            return False
        return True

    def update_for_chat(
        self, project_id: str, username: str, session_id: str, changes: Mapping[str, Any]
    ) -> None:
        """Set ``changes`` on the project's snapshot of the user's chat, if there is one."""
        AgentChatShareDocument.get_collection().update_one(
            _of_chat(project_id, username, session_id), {"$set": dict(changes)}
        )

    def delete(self, share_id: str, *, project_id: str) -> None:
        """Remove the snapshot with this ID shared with ``project_id``."""
        AgentChatShareDocument.get_collection().delete_one(
            {"share_id": share_id, "project_id": project_id}
        )

    def delete_for_chat(self, username: str, session_id: str) -> None:
        """Remove every snapshot of the user's chat, in every project."""
        AgentChatShareDocument.get_collection().delete_many(
            {"owner_username": username, "source_session_id": session_id}
        )


__all__ = [
    "AgentChatShareBlock",
    "AgentChatShareMessage",
    "AgentChatShareRecord",
    "MongoAgentChatShareRepository",
]
