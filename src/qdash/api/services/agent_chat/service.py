"""CRUD for per-user agent chat sessions, composed from the ``agent_chat`` modules."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError

from qdash.api.schemas.agent_chat_session import ListAgentChatSessionsResponse
from qdash.api.services.agent_chat import branching, removal, store
from qdash.api.services.agent_chat.merge import merge_saved_messages
from qdash.api.services.agent_chat.serialization import to_doc_message, to_response, to_summary
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from qdash.api.schemas.agent_chat_session import (
        AgentChatSessionResponse,
        CreateAgentChatBranchRequest,
        CreateAgentChatSessionRequest,
        UpdateAgentChatSessionRequest,
    )
    from qdash.api.services.agent_chat.branching import ForkRuntime
    from qdash.api.services.agent_chat.removal import ReleaseStore, StopChat


class AgentChatSessionService:
    """CRUD for per-user agent chat sessions."""

    def list_sessions(self, *, username: str) -> ListAgentChatSessionsResponse:
        docs = (
            AgentChatSessionDocument.find(
                AgentChatSessionDocument.username == username, store.VISIBLE
            )
            .sort("-updated_at")
            .to_list()
        )
        return ListAgentChatSessionsResponse(sessions=[to_summary(d) for d in docs])

    def get_session(
        self, *, username: str, session_id: str, project_id: str | None
    ) -> AgentChatSessionResponse:
        """The session; its recorded turn only when it was sent from ``project_id``.

        ``project_id`` is the project the reader is in and may read (None: none).
        """
        doc = store.require_session(username, session_id)
        return to_response(doc, turn_project=project_id)

    def create_session(
        self,
        *,
        username: str,
        request: CreateAgentChatSessionRequest,
    ) -> AgentChatSessionResponse:
        if store.id_taken(username, request.session_id):
            # The ID of a deleted chat whose store is still used or not removed yet.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Session {request.session_id} already exists",
            )
        timestamp = now()
        doc = AgentChatSessionDocument(
            username=username,
            session_id=request.session_id,
            title=request.title,
            context=request.context.to_stored() if request.context is not None else None,
            messages=[to_doc_message(m) for m in request.messages],
            created_at=timestamp,
            updated_at=timestamp,
        )
        try:
            doc.insert()
        except DuplicateKeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Session {request.session_id} already exists",
            ) from exc
        return to_response(doc)

    def update_session(
        self,
        *,
        username: str,
        session_id: str,
        request: UpdateAgentChatSessionRequest,
    ) -> AgentChatSessionResponse:
        incoming = (
            [to_doc_message(m) for m in request.messages] if request.messages is not None else None
        )
        for _ in range(store.WRITE_ATTEMPTS):
            doc = store.require_session(username, session_id)
            changes: dict[str, Any] = {"updated_at": now()}
            if request.title is not None:
                changes["title"] = request.title
            if request.context is not None:
                changes["context"] = request.context.to_stored()
            query: dict[str, Any] = {"_id": doc.id, **store.VISIBLE}
            update: dict[str, Any] = {"$set": changes}
            if incoming is not None:
                # The messages of the turn the server records are its own: a save made
                # from an older copy keeps them, and is merged again if a server write
                # lands in between (``revision``).
                merged = merge_saved_messages(doc, incoming)
                changes["messages"] = [m.model_dump() for m in merged]
                query.update(store.at_revision(doc.revision))
                update["$inc"] = {"revision": 1}
            # Never a whole-document save: a save racing a delete would bring the chat back.
            result = store.sessions_collection().update_one(query, update)
            if result.matched_count:
                return to_response(store.reload(doc.id))
            if store.find_session(username, session_id) is None:
                break
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The chat changed while it was saved; try again",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {session_id} not found",
        )

    async def delete_session(
        self,
        *,
        username: str,
        session_id: str,
        stop_chat: StopChat,
        release_store: ReleaseStore,
        on_hidden: Callable[[], Awaitable[None]] | None = None,
    ) -> bool:
        """Delete the session; return whether the runtime state it leaves is settled.

        The session is hidden at once, as a tombstone, and its own turn is
        stopped, never one of another branch of its store. A store holds a chat
        and every branch of it: while another session, a pending branch
        included, uses it, the tombstone goes and the store stays. Otherwise the
        runtime removes the store, and the tombstone stays until it confirmed
        that, so a failure is retried by deleting the session again or by
        ``reclaim``. When the runtime could not say whether it stopped the turn,
        the tombstone stays even while the store is used, so that a retry can
        still find the chat and stop it.

        ``on_hidden`` runs once the session is hidden, before its turn is stopped
        or its store removed, so what it removes is gone even when a later step
        fails; deleting the session again runs it again.
        """
        doc = await asyncio.to_thread(removal.tombstone_session, username, session_id)
        if on_hidden is not None:
            await on_hidden()
        store_id = store.store_of(doc)
        if doc.branch is None or doc.branch.status == "ready":
            await removal.stop_deleted(doc, stop_chat)
        return await removal.settle_store(username, store_id, release_store)

    async def reclaim(
        self,
        *,
        username: str,
        release_store: ReleaseStore,
        stop_chat: StopChat | None = None,
    ) -> None:
        """Clean up what failed requests of the user left behind.

        A pending branch whose request lease is over is taken over and removed:
        its request failed, or the client lost it, and nobody retried. The
        runtime may have forked it, and that conversation stays in the store
        until the store is removed. A deleted chat whose turn was not confirmed
        stopped is stopped again (with ``stop_chat``). A store whose removal
        failed is removed again. Bounded by ``RECLAIM_LIMIT`` per call.
        """
        for doc in await asyncio.to_thread(branching.expired_pending, username):
            operation = uuid.uuid4().hex
            claimed = await asyncio.to_thread(branching.try_claim, doc, operation)
            if claimed is not None:
                await branching.abandon_branch(claimed, operation, release_store)
        if stop_chat is not None:
            for doc in await asyncio.to_thread(removal.unstopped, username):
                await removal.stop_deleted(doc, stop_chat)
        for store_id in await asyncio.to_thread(removal.tombstoned_stores, username):
            await removal.settle_store(username, store_id, release_store)

    async def branch_session(
        self,
        *,
        username: str,
        source_session_id: str,
        request: CreateAgentChatBranchRequest,
        project_id: str | None,
        fork: ForkRuntime,
        release_store: ReleaseStore,
    ) -> AgentChatSessionResponse:
        """Branch a chat at one of its saved answers into a new session.

        The new session is recorded first as a pending branch held by this
        request: hidden from the chat list, but a user of the source's store, so
        deleting the source meanwhile keeps the store. The runtime then forks the
        conversation, and only then does the session become ready, with the
        conversation the runtime created.

        Sending the same request again returns the same branch once it is ready.
        While another request holds the pending branch it is refused (409) and
        changes nothing. After a failure that left the branch pending, the retry
        takes it over (at once when the runtime answered, after the lease
        otherwise) and the runtime's fork, idempotent by target, finishes it. A
        refusal by the runtime, or a source deleted meanwhile, removes the
        pending branch, and with it the store when nothing else uses it.

        The session gets a copy of the source's messages through the selected
        answer. The answer must be one the chat saved with its runtime entry ID;
        the runtime checks it is a completed answer of the source's conversation.
        """
        return await branching.branch_session(
            username=username,
            source_session_id=source_session_id,
            request=request,
            project_id=project_id,
            fork=fork,
            release_store=release_store,
        )
