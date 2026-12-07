"""Deleting chats as tombstones and removing the store once nothing uses it.

A deleted chat that was the last user of its store stays as a hidden
*tombstone* (``deleted_at``) until the runtime confirms the store is gone;
deleting it again, or the cleanup, retries the removal. A deleted chat whose
turn could not be confirmed stopped (``stop_pending``) stays too, also while a
branch still uses the store, until a retry confirms that nothing of it runs.
Removal runs under the store's teardown (see ``agent_chat.store``).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException, status

from qdash.api.services.agent_chat import store
from qdash.api.services.agent_chat.runtime_target import RuntimeTarget
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from bson import ObjectId

logger = logging.getLogger(__name__)

StopOutcome = Literal["stopped", "not_running", "unknown"]
"""What stopping a chat's turn did: stopped it, found none running, or could not tell."""

# Remove a store no session uses any more from the runtime: (store, the generation to
# remove, the deleted chats in it, whose turns may be stopped when they hold it) ->
# whether that generation of the store is gone.
ReleaseStore = Callable[[str, str, list[tuple[str, RuntimeTarget]]], Awaitable[bool]]
# Stop the turn of exactly one chat, if one runs: (session, where it lives) -> what it did.
StopChat = Callable[[str, RuntimeTarget], Awaitable[StopOutcome]]


def tombstone_session(username: str, session_id: str) -> AgentChatSessionDocument:
    """Hide a visible session as deleted, or find one deleted before whose store is kept."""
    doc = store.find_session(username, session_id)
    if doc is not None:
        store.sessions_collection().update_one(
            {"_id": doc.id, **store.LIVE}, {"$set": {"deleted_at": now()}}
        )
        return doc
    kept = store.find_one({"username": username, "session_id": session_id, **store.TOMBSTONE})
    if kept is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {session_id} not found",
        )
    return kept


async def stop_deleted(doc: AgentChatSessionDocument, stop_chat: StopChat) -> None:
    """Stop exactly this deleted chat's turn; keep it findable while that is unconfirmed.

    Also work the runtime's store kept for it from before a restart: no
    later turn of a deleted chat would recover it, and until it is stopped
    the store's other branches cannot start.
    """
    store_id = store.store_of(doc)
    generation = await asyncio.to_thread(store.store_generation, doc.username, store_id)
    outcome = await stop_chat(
        doc.session_id, RuntimeTarget(store_id, doc.conversation_id, generation)
    )
    await asyncio.to_thread(
        store.sessions_collection().update_one,
        {"_id": doc.id, **store.TOMBSTONE},
        {"$set": {"stop_pending": outcome == "unknown"}},
    )


async def settle_store(username: str, store_id: str, release_store: ReleaseStore) -> bool:
    """Drop the store's tombstones once it is used by a live session or removed.

    Tombstones are marked before this check, so of two last sessions deleted
    at once at least one sees no live session and removes the store. The
    check and the removal run while this request holds the store's teardown
    (see ``agent_chat.store``); a request that cannot get it leaves the
    store to the one that holds it and reports it unsettled.
    """
    tombstones = {**store.store_users(username, store_id), **store.TOMBSTONE}
    operation = uuid.uuid4().hex
    if not await asyncio.to_thread(store.acquire_teardown, username, store_id, operation):
        logger.info("Store %s of %s is being torn down by another request", store_id, username)
        return False

    def deleted_chats() -> (
        tuple[str, list[ObjectId | None], list[tuple[str, RuntimeTarget]]] | None
    ):
        docs = AgentChatSessionDocument.find(tombstones).to_list()
        if store.store_live(username, store_id):
            # A concurrent deletion may mark the last live session after this check.
            # Keep its tombstone so that a failed runtime removal remains retryable,
            # and keep a chat whose turn was not confirmed stopped, to stop it later.
            settled = [doc.id for doc in docs if not doc.stop_pending]
            store.sessions_collection().delete_many({**tombstones, "_id": {"$in": settled}})
            return None
        generation = store.store_generation(username, store_id)
        return (
            generation,
            [doc.id for doc in docs],
            [
                (doc.session_id, RuntimeTarget(store_id, doc.conversation_id, generation))
                for doc in docs
                if doc.branch is None or doc.branch.status == "ready"
            ],
        )

    try:
        remaining = await asyncio.to_thread(
            lambda: AgentChatSessionDocument.find_one(tombstones).run() is not None
        )
        if not remaining:
            # An earlier teardown removed the store and its tombstones: nothing is
            # left to remove, and a store of the same name now is a new chat's.
            return True
        found = await asyncio.to_thread(deleted_chats)
        if found is None:
            return True
        generation, read, chats = found
        if not await asyncio.to_thread(store.holds_teardown, username, store_id, operation):
            return False
        if not await release_store(store_id, generation, chats):
            logger.warning("Runtime store %s of %s is kept for a later removal", store_id, username)
            return False

        def forget() -> None:
            # Only what this teardown read: a call that outlived its lease must
            # not forget the tombstones or the generation of a chat created again.
            store.sessions_collection().delete_many({**tombstones, "_id": {"$in": read}})
            store.forget_generation(username, store_id, generation)

        await asyncio.to_thread(forget)
        return True
    finally:
        await asyncio.to_thread(store.release_teardown, username, store_id, operation)


def unstopped(username: str) -> list[AgentChatSessionDocument]:
    """Deleted chats whose turn was not confirmed stopped."""
    return store.find_limited({"username": username, **store.TOMBSTONE, "stop_pending": True})


def tombstoned_stores(username: str) -> list[str]:
    docs = store.find_limited({"username": username, **store.TOMBSTONE})
    return list(dict.fromkeys(store.store_of(doc) for doc in docs))
