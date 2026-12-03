"""Where the runtime keeps a chat, resolved from its stored session only."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.api.services.agent_chat.store import store_generation, store_of, teardown_held
from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from qdash.api.services.chat_types import RuntimeTargetPayload


@dataclass(frozen=True)
class RuntimeTarget:
    """Where the runtime keeps one chat: its store and its conversation there (None: root).

    ``generation`` names the store's incarnation (see ``agent_chat.store``); None
    only for a store that is not a chat's, such as a one-off analysis.
    """

    store_session_id: str
    conversation_id: str | None = None
    generation: str | None = None

    def payload(self) -> RuntimeTargetPayload:
        """The runtime request fields that name it."""
        payload: RuntimeTargetPayload = {"store_session_id": self.store_session_id}
        if self.conversation_id is not None:
            payload["store_conversation_id"] = self.conversation_id
        if self.generation is not None:
            payload["store_generation"] = self.generation
        return payload


class ChatUnavailableError(Exception):
    """The chat cannot reach the runtime: a branch still being created, or a deleted chat."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def resolve_runtime_target(username: str, session_id: str) -> RuntimeTarget:
    """Where the runtime keeps this user's chat, from the stored session only.

    A chat with no stored session yet (a new one, saved after its first turn)
    is its own store's root. A deleted chat whose store its branches still use
    is not reopened under its old ID.
    """
    doc = AgentChatSessionDocument.find_one(
        AgentChatSessionDocument.username == username,
        AgentChatSessionDocument.session_id == session_id,
    ).run()
    if doc is not None:
        if doc.deleted_at is not None:
            raise ChatUnavailableError(404, f"Chat session {session_id} not found")
        if doc.branch is not None and doc.branch.status == "pending":
            raise ChatUnavailableError(409, "This branch is still being created; try again")
        store = store_of(doc)
        return RuntimeTarget(store, doc.conversation_id, store_generation(username, store))
    in_use = AgentChatSessionDocument.find_one(
        {"username": username, "store_session_id": session_id}
    ).run()
    if in_use is not None:
        raise ChatUnavailableError(404, f"Chat session {session_id} not found")
    if teardown_held(username, session_id):
        # A store of this name is being removed: a new chat must not write it meanwhile.
        raise ChatUnavailableError(409, "This chat ID is being cleaned up; try again shortly")
    return RuntimeTarget(session_id, generation=store_generation(username, session_id))


async def runtime_target(username: str, session_id: str) -> RuntimeTarget:
    """``resolve_runtime_target`` off the event loop."""
    return await asyncio.to_thread(resolve_runtime_target, username, session_id)
