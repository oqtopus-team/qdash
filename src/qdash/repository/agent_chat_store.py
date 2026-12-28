"""Repository for the teardown leases and generations of Agent chat runtime stores.

Each owner and store has at most one teardown (``copilot_store_teardown``) and one current
generation (``copilot_store_generation``), both keyed by the owner and store in ``_id``. The
API service decides what a teardown or a generation means (see
``qdash.api.services.agent.chat.store``); this module only reads and writes them atomically.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from datetime import timedelta

    from pymongo.collection import Collection


def store_key(username: str, store: str) -> str:
    """The ``_id`` of one owner's store in the teardown and generation collections."""
    return f"{username}\x00{store}"


def _teardowns() -> Collection[dict[str, Any]]:
    # Legacy physical name kept from the Copilot era; renaming would drop live leases.
    return AgentChatSessionDocument.get_collection().database["copilot_store_teardown"]


def _generations() -> Collection[dict[str, Any]]:
    # Legacy physical name kept from the Copilot era; renaming would reset generations.
    return AgentChatSessionDocument.get_collection().database["copilot_store_generation"]


class MongoAgentChatStoreRepository:
    """Hold, check and release store teardowns, and record store generations."""

    # --- teardowns -----------------------------------------------------------------------

    def teardown_held(self, username: str, store: str) -> bool:
        """Whether a request holds the store's teardown now."""
        held = _teardowns().find_one(
            {"_id": store_key(username, store), "lease_expires_at": {"$gt": now()}}
        )
        return held is not None

    def acquire_teardown(
        self, username: str, store: str, operation_id: str, *, lease: timedelta
    ) -> bool:
        """Hold the store's teardown for ``operation_id``; False while another request holds it.

        One atomic upsert on the store's own ``_id``: it takes a teardown whose lease
        ran out, and fails on the duplicate ``_id`` of one still held.
        """
        timestamp = now()
        try:
            _teardowns().find_one_and_update(
                {"_id": store_key(username, store), "lease_expires_at": {"$lte": timestamp}},
                {
                    "$set": {
                        "username": username,
                        "store_session_id": store,
                        "operation_id": operation_id,
                        "lease_expires_at": timestamp + lease,
                    }
                },
                upsert=True,
            )
        except DuplicateKeyError:
            return False
        return True

    def holds_teardown(self, username: str, store: str, operation_id: str) -> bool:
        """Whether ``operation_id`` still holds the store's teardown, its lease not over."""
        held = _teardowns().find_one(
            {
                "_id": store_key(username, store),
                "operation_id": operation_id,
                "lease_expires_at": {"$gt": now()},
            }
        )
        return held is not None

    def release_teardown(self, username: str, store: str, operation_id: str) -> None:
        """Release the store's teardown if ``operation_id`` still holds it."""
        _teardowns().delete_one({"_id": store_key(username, store), "operation_id": operation_id})

    # --- generations ---------------------------------------------------------------------

    def store_generation(self, username: str, store: str) -> str:
        """The generation of the store's current incarnation, created when it has none.

        One atomic upsert on the store's own ``_id``, so concurrent requests agree on
        one generation.
        """
        key = store_key(username, store)
        for _ in range(2):
            try:
                doc = _generations().find_one_and_update(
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
        doc = _generations().find_one({"_id": key})
        if doc is None:
            msg = f"Could not record a generation for store {store}"
            raise RuntimeError(msg)
        return str(doc["generation"])

    def forget_generation(self, username: str, store: str, generation: str) -> None:
        """Forget ``generation`` once its store is removed; a newer one is kept."""
        _generations().delete_one({"_id": store_key(username, store), "generation": generation})


__all__ = ["MongoAgentChatStoreRepository", "store_key"]
