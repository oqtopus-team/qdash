"""Session lookups and the store a chat's runtime state lives in.

Removing a store is a *teardown* held by one request at a time, for a bounded
lease (``TEARDOWN_LEASE``), recorded through ``qdash.repository.agent_chat_store``. While
it is held, the store's name is taken, so no chat recreated under the same ID
can write a new store that the teardown would then remove. A request reads
whether the store is in use only after it holds the teardown, and calls the
runtime only while tombstones remain: once a teardown removed the store and its
tombstones, a later one finds nothing to remove and never calls the runtime.

The lease only keeps teardowns from running at once; it is not what keeps a
late one from removing a newer store. Every incarnation of a store has its own
*generation*, created when a request first
needs the store and sent with every runtime request about it. The runtime
creates, opens, stops, and removes a store only for the generation it was
created with, and remembers the generations it removed (see the agent
runtime's ``store-identity.ts``). A teardown removes the generation it read,
then forgets that generation and only the tombstones it read, so a teardown
that outlived its lease, or a retry of one, never removes or forgets a chat
created again under the same ID.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import HTTPException, status

from qdash.repository.agent_chat_session import (
    AgentChatSessionRecord,
    MongoAgentChatSessionRepository,
)
from qdash.repository.agent_chat_store import MongoAgentChatStoreRepository

sessions = MongoAgentChatSessionRepository()
"""The chat sessions, read and conditionally updated so a write never races a delete."""

stores = MongoAgentChatStoreRepository()
"""The teardowns and generations of the runtime stores."""

WRITE_ATTEMPTS = 8
"""How often a write of messages is tried again after another write landed first."""

RECLAIM_LIMIT = 20
"""At most this many pending branches and stores are cleaned up per ``reclaim`` call."""

TEARDOWN_LEASE = timedelta(minutes=5)
"""How long a request holds a store's teardown: longer than its runtime calls, which time out."""


def reload(doc: AgentChatSessionRecord) -> AgentChatSessionRecord:
    stored = sessions.find_by_id(doc)
    if stored is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")
    return stored


def find_session(
    username: str, session_id: str, *, pending: bool = False
) -> AgentChatSessionRecord | None:
    """A session that is not deleted; a pending branch only with ``pending``."""
    return sessions.find_session(username, session_id, pending=pending)


def require_session(username: str, session_id: str) -> AgentChatSessionRecord:
    doc = find_session(username, session_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {session_id} not found",
        )
    return doc


def id_taken(username: str, session_id: str) -> bool:
    """Whether a new chat cannot take the ID: a session, kept or not, or a store uses it."""
    return sessions.find(username, session_id) is not None or store_in_use(username, session_id)


def store_of(doc: AgentChatSessionRecord) -> str:
    """The session whose runtime store the chat uses."""
    return doc.store_session_id or doc.session_id


def store_in_use(username: str, store: str) -> bool:
    """Whether the store's name is taken: a session, pending or deleted but kept, names it,
    or a request is tearing the store down."""
    return sessions.store_used(username, store) or teardown_held(username, store)


def store_live(username: str, store: str) -> bool:
    """Whether a session that is not deleted, a pending branch included, still uses the store."""
    return sessions.store_live(username, store)


def teardown_held(username: str, store: str) -> bool:
    """Whether a request holds the store's teardown now."""
    return stores.teardown_held(username, store)


def acquire_teardown(username: str, store: str, operation_id: str) -> bool:
    """Hold the store's teardown for ``operation_id``; False while another request holds it."""
    return stores.acquire_teardown(username, store, operation_id, lease=TEARDOWN_LEASE)


def holds_teardown(username: str, store: str, operation_id: str) -> bool:
    """Whether ``operation_id`` still holds the store's teardown, its lease not over."""
    return stores.holds_teardown(username, store, operation_id)


def release_teardown(username: str, store: str, operation_id: str) -> None:
    stores.release_teardown(username, store, operation_id)


def store_generation(username: str, store: str) -> str:
    """The generation of the store's current incarnation, created when it has none.

    Concurrent requests agree on one generation. A store created before generations
    existed gets one here, and the runtime adopts it with the first request that names it.
    """
    return stores.store_generation(username, store)


def forget_generation(username: str, store: str, generation: str) -> None:
    """Forget ``generation`` once its store is removed; a newer one is kept."""
    stores.forget_generation(username, store, generation)
