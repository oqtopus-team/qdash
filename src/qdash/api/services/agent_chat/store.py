"""Session lookups and the store a chat's runtime state lives in.

Removing a store is a *teardown* held by one request at a time, for a bounded
lease (``TEARDOWN_LEASE``), in the ``copilot_store_teardown`` collection. While
it is held, the store's name is taken, so no chat recreated under the same ID
can write a new store that the teardown would then remove. A request reads
whether the store is in use only after it holds the teardown, and calls the
runtime only while tombstones remain: once a teardown removed the store and its
tombstones, a later one finds nothing to remove and never calls the runtime.

The lease only keeps teardowns from running at once; it is not what keeps a
late one from removing a newer store. Every incarnation of a store has its own
*generation* (``copilot_store_generation``), created when a request first
needs the store and sent with every runtime request about it. The runtime
creates, opens, stops, and removes a store only for the generation it was
created with, and remembers the generations it removed (see the agent
runtime's ``store-identity.ts``). A teardown removes the generation it read,
then forgets that generation and only the tombstones it read, so a teardown
that outlived its lease, or a retry of one, never removes or forgets a chat
created again under the same ID.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, cast

from fastapi import HTTPException, status
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bson import ObjectId
    from pymongo.collection import Collection

# Sessions a client can see: a branch the runtime has not forked yet, and a deleted
# chat kept until its store is removed, are hidden.
VISIBLE: Final[Mapping[str, Any]] = {"branch.status": {"$ne": "pending"}, "deleted_at": None}
# Sessions that still use their store: every one but a tombstone.
LIVE: Final[Mapping[str, Any]] = {"deleted_at": None}
TOMBSTONE: Final[Mapping[str, Any]] = {"deleted_at": {"$ne": None}}

WRITE_ATTEMPTS = 8
"""How often a write of messages is tried again after another write landed first."""

RECLAIM_LIMIT = 20
"""At most this many pending branches and stores are cleaned up per ``reclaim`` call."""

TEARDOWN_LEASE = timedelta(minutes=5)
"""How long a request holds a store's teardown: longer than its runtime calls, which time out."""


def sessions_collection() -> Collection[dict[str, Any]]:
    """The raw session collection, for conditional writes that must not race a delete."""
    return AgentChatSessionDocument.get_motor_collection()


def find_one(*criteria: Mapping[str, Any] | bool) -> AgentChatSessionDocument | None:
    return cast(
        "AgentChatSessionDocument | None", AgentChatSessionDocument.find_one(*criteria).run()
    )


def find_limited(query: Mapping[str, Any]) -> list[AgentChatSessionDocument]:
    docs = AgentChatSessionDocument.find(query).limit(RECLAIM_LIMIT).to_list()
    return cast("list[AgentChatSessionDocument]", docs)


def reload(doc_id: ObjectId | None) -> AgentChatSessionDocument:
    doc = find_one({"_id": doc_id})
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found")
    return doc


def find_session(
    username: str, session_id: str, *, pending: bool = False
) -> AgentChatSessionDocument | None:
    """A session that is not deleted; a pending branch only with ``pending``."""
    return find_one(
        AgentChatSessionDocument.username == username,
        AgentChatSessionDocument.session_id == session_id,
        LIVE if pending else VISIBLE,
    )


def require_session(username: str, session_id: str) -> AgentChatSessionDocument:
    doc = find_session(username, session_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {session_id} not found",
        )
    return doc


def id_taken(username: str, session_id: str) -> bool:
    """Whether a new chat cannot take the ID: a session, kept or not, or a store uses it."""
    doc = AgentChatSessionDocument.find_one({"username": username, "session_id": session_id}).run()
    return doc is not None or store_in_use(username, session_id)


def at_revision(revision: int) -> dict[str, Any]:
    """Match a document still at ``revision`` (a missing field is revision 0)."""
    return {"revision": revision} if revision else {"revision": {"$in": [0, None]}}


def store_of(doc: AgentChatSessionDocument) -> str:
    """The session whose runtime store the chat uses."""
    return doc.store_session_id or doc.session_id


def store_users(username: str, store: str) -> dict[str, Any]:
    """Every session of ``username`` that uses ``store``, pending branches included."""
    return {
        "username": username,
        "$or": [
            {"store_session_id": store},
            {"session_id": store, "store_session_id": None},
        ],
    }


def store_in_use(username: str, store: str) -> bool:
    """Whether the store's name is taken: a session, pending or deleted but kept, names it,
    or a request is tearing the store down."""
    return AgentChatSessionDocument.find_one(
        store_users(username, store)
    ).run() is not None or teardown_held(username, store)


def store_live(username: str, store: str) -> bool:
    """Whether a session that is not deleted, a pending branch included, still uses the store."""
    query = {**store_users(username, store), **LIVE}
    return AgentChatSessionDocument.find_one(query).run() is not None


def teardowns() -> Collection[dict[str, Any]]:
    """The store teardowns being run: one per owner and store at most (``_id``)."""
    # Legacy physical name kept from the Copilot era; renaming would drop live leases.
    return sessions_collection().database["copilot_store_teardown"]


def teardown_key(username: str, store: str) -> str:
    return f"{username}\x00{store}"


def teardown_held(username: str, store: str) -> bool:
    """Whether a request holds the store's teardown now."""
    held = teardowns().find_one(
        {"_id": teardown_key(username, store), "lease_expires_at": {"$gt": now()}}
    )
    return held is not None


def acquire_teardown(username: str, store: str, operation_id: str) -> bool:
    """Hold the store's teardown for ``operation_id``; False while another request holds it.

    One atomic upsert on the store's own ``_id``: it takes a teardown whose lease
    ran out, and fails on the duplicate ``_id`` of one still held.
    """
    timestamp = now()
    try:
        teardowns().find_one_and_update(
            {"_id": teardown_key(username, store), "lease_expires_at": {"$lte": timestamp}},
            {
                "$set": {
                    "username": username,
                    "store_session_id": store,
                    "operation_id": operation_id,
                    "lease_expires_at": timestamp + TEARDOWN_LEASE,
                }
            },
            upsert=True,
        )
    except DuplicateKeyError:
        return False
    return True


def holds_teardown(username: str, store: str, operation_id: str) -> bool:
    """Whether ``operation_id`` still holds the store's teardown, its lease not over."""
    held = teardowns().find_one(
        {
            "_id": teardown_key(username, store),
            "operation_id": operation_id,
            "lease_expires_at": {"$gt": now()},
        }
    )
    return held is not None


def release_teardown(username: str, store: str, operation_id: str) -> None:
    teardowns().delete_one({"_id": teardown_key(username, store), "operation_id": operation_id})


def generations() -> Collection[dict[str, Any]]:
    """The current generation of each store: one per owner and store (``_id``)."""
    # Legacy physical name kept from the Copilot era; renaming would reset generations.
    return sessions_collection().database["copilot_store_generation"]


def store_generation(username: str, store: str) -> str:
    """The generation of the store's current incarnation, created when it has none.

    One atomic upsert on the store's own ``_id``, so concurrent requests agree on
    one generation. A store created before generations existed gets one here,
    and the runtime adopts it with the first request that names it.
    """
    key = teardown_key(username, store)
    for _ in range(2):
        try:
            doc = generations().find_one_and_update(
                {"_id": key},
                {
                    "$setOnInsert": {
                        "username": username,
                        "store_session_id": store,
                        "generation": uuid.uuid4().hex,
                        "created_at": now(),
                    }
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # Another request inserted it first; read theirs.
            continue
        if doc is not None:
            return str(doc["generation"])
    doc = generations().find_one({"_id": key})
    if doc is None:
        msg = f"Could not record a generation for store {store}"
        raise RuntimeError(msg)
    return str(doc["generation"])


def forget_generation(username: str, store: str, generation: str) -> None:
    """Forget ``generation`` once its store is removed; a newer one is kept."""
    generations().delete_one({"_id": teardown_key(username, store), "generation": generation})
