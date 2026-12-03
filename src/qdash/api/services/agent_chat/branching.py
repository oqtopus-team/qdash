"""Branching a chat at one of its saved answers into a new session.

A branch is recorded *pending* before the runtime forks it, held by the
request creating it (``branch.operation_id``) for a bounded lease
(``BRANCH_LEASE``). Only that request finishes or removes it; a duplicate
request is refused while the lease runs. A request that failed without
knowing whether the runtime forked leaves it pending and counted. Once the
lease is over, the same request again takes it over, and the cleanup
(``AgentChatSessionService.reclaim``) removes one nobody retried.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError

from qdash.api.services.agent_chat import store
from qdash.api.services.agent_chat.removal import settle_store
from qdash.api.services.agent_chat.serialization import to_response
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import AgentChatBranchOrigin, AgentChatSessionDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_chat_session import (
        AgentChatSessionResponse,
        CreateAgentChatBranchRequest,
    )
    from qdash.api.services.agent_chat.removal import ReleaseStore

logger = logging.getLogger(__name__)

BRANCH_LEASE = timedelta(minutes=2)
"""How long a branch request holds its pending branch: longer than its runtime fork call."""


@dataclass(frozen=True)
class ForkedBranch:
    """What the runtime answered for a fork: the branch conversation, and whether it is new."""

    conversation_id: str
    created: bool


class BranchRefusedError(Exception):
    """The runtime answered and refused the fork; it created nothing."""

    def __init__(self, status_code: int, detail: str, reason: str | None = None) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.reason = reason


class ForkSettledError(RuntimeError):
    """The fork request ended without a usable answer: the runtime failed it, or never got it.

    Whether the runtime forked is not known, but nothing runs for the request any
    more, so a retry need not wait for the request's lease.
    """


# Fork one branch in the runtime: (store, source conversation or None for the root,
# entry, target session) -> the branch. Raises BranchRefusedError when the runtime
# refused it, ForkSettledError when the request is over and it is not known whether
# the runtime forked, anything else when the request may still be running there.
ForkRuntime = Callable[[str, str | None, str, str], Awaitable[ForkedBranch]]


@dataclass(frozen=True)
class _BegunBranch:
    """The target session a branch request works on, and whether its source is gone."""

    doc: AgentChatSessionDocument
    source_missing: bool = False


async def branch_session(
    *,
    username: str,
    source_session_id: str,
    request: CreateAgentChatBranchRequest,
    project_id: str | None,
    fork: ForkRuntime,
    release_store: ReleaseStore,
) -> AgentChatSessionResponse:
    """Branch a chat; see ``AgentChatSessionService.branch_session``."""
    operation = uuid.uuid4().hex
    begun = await asyncio.to_thread(
        begin_branch,
        username=username,
        source_session_id=source_session_id,
        request=request,
        project_id=project_id,
        operation_id=operation,
    )
    target = begun.doc
    if target.branch is None:
        raise RuntimeError(f"Branched session {target.session_id} has no branch record")
    if target.branch.status == "ready":
        return to_response(target)
    # Read after the pending session was stored: a source deleted before that may
    # have taken its store with it, one deleted after it leaves the store.
    if begun.source_missing or (
        await asyncio.to_thread(store.find_session, username, source_session_id) is None
    ):
        await abandon_branch(target, operation, release_store)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {source_session_id} not found",
        )
    try:
        forked = await fork(
            store.store_of(target),
            target.branch.source_conversation_id,
            request.entry_id,
            target.session_id,
        )
    except BranchRefusedError as exc:
        await abandon_branch(target, operation, release_store)
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except ForkSettledError:
        await _release_lease(target, operation)
        raise
    try:
        finished = await asyncio.to_thread(finish_branch, target, forked, operation)
    except HTTPException:
        raise
    except Exception:
        # The runtime answered; only recording it failed. The retry finishes it.
        await _release_lease(target, operation)
        raise
    return to_response(finished)


def begin_branch(
    *,
    username: str,
    source_session_id: str,
    request: CreateAgentChatBranchRequest,
    project_id: str | None,
    operation_id: str,
) -> _BegunBranch:
    """The target session: ready from an earlier request, or pending and held by this one."""
    target_id = request.target_session_id
    if target_id == source_session_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A chat cannot be its own branch"
        )
    existing = store.find_session(username, target_id, pending=True)
    same_request = existing is not None and _requested_as(
        existing, source_session_id, request.entry_id
    )
    if same_request and existing.branch is not None and existing.branch.status == "ready":
        # A replay: the branch is the user's own, whatever the source's history is now.
        return _BegunBranch(existing)
    source = store.find_session(username, source_session_id)
    if source is None:
        if same_request and existing is not None:
            # Its source was deleted since: the request takes the branch over to remove it.
            return _BegunBranch(_claim(existing, operation_id), source_missing=True)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session {source_session_id} not found",
        )
    cut = next(
        (
            index
            for index, message in enumerate(source.messages)
            if message.role == "assistant" and message.entry_id == request.entry_id
        ),
        None,
    )
    if cut is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This answer is not saved with its runtime entry; it cannot be branched from",
        )
    if existing is None:
        if store.id_taken(username, target_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Session {target_id} already exists",
            )
        timestamp = now()
        doc = AgentChatSessionDocument(
            username=username,
            session_id=target_id,
            title=source.title,
            context=source.context,
            messages=[message.model_copy(deep=True) for message in source.messages[: cut + 1]],
            store_session_id=store.store_of(source),
            branch=AgentChatBranchOrigin(
                source_session_id=source.session_id,
                source_entry_id=request.entry_id,
                source_conversation_id=source.conversation_id,
                project_id=project_id,
                status="pending",
                operation_id=operation_id,
                lease_expires_at=timestamp + BRANCH_LEASE,
                created_at=timestamp,
            ),
            created_at=timestamp,
            updated_at=timestamp,
        )
        try:
            doc.insert()
            return _BegunBranch(doc)
        except DuplicateKeyError:
            existing = store.find_session(username, target_id, pending=True)
    if existing is None or not _same_branch(existing, source, request.entry_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Session {target_id} already exists",
        )
    if existing.branch is not None and existing.branch.status == "ready":
        return _BegunBranch(existing)
    return _BegunBranch(_claim(existing, operation_id))


def _claim(doc: AgentChatSessionDocument, operation_id: str) -> AgentChatSessionDocument:
    claimed = try_claim(doc, operation_id)
    if claimed is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This branch is still being created; try again in a moment",
        )
    return claimed


def try_claim(doc: AgentChatSessionDocument, operation_id: str) -> AgentChatSessionDocument | None:
    """Take a pending branch over from a request whose lease is over; None while it runs."""
    timestamp = now()
    result = store.sessions_collection().update_one(
        {
            "_id": doc.id,
            "branch.status": "pending",
            **store.LIVE,
            "$or": [
                {"branch.lease_expires_at": None},
                {"branch.lease_expires_at": {"$lte": timestamp}},
            ],
        },
        {
            "$set": {
                "branch.operation_id": operation_id,
                "branch.lease_expires_at": timestamp + BRANCH_LEASE,
            }
        },
    )
    return store.reload(doc.id) if result.matched_count else None


async def _release_lease(target: AgentChatSessionDocument, operation_id: str) -> None:
    """Let a retry take the pending branch over at once (best effort)."""

    def release() -> None:
        store.sessions_collection().update_one(
            {"_id": target.id, "branch.status": "pending", "branch.operation_id": operation_id},
            {"$set": {"branch.lease_expires_at": None}},
        )

    try:
        await asyncio.to_thread(release)
    except Exception:
        logger.warning("Could not release branch %s for a retry", target.session_id, exc_info=True)


def finish_branch(
    target: AgentChatSessionDocument, forked: ForkedBranch, operation_id: str
) -> AgentChatSessionDocument:
    """Make the pending branch ready, only while this request still holds it."""
    result = store.sessions_collection().update_one(
        {
            "_id": target.id,
            "branch.status": "pending",
            "branch.operation_id": operation_id,
            **store.LIVE,
        },
        {
            "$set": {
                "conversation_id": forked.conversation_id,
                "branch.status": "ready",
                "branch.operation_id": None,
                "branch.lease_expires_at": None,
                "updated_at": now(),
            }
        },
    )
    if result.matched_count == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This branch was taken over or removed while it was created; try again",
        )
    return store.reload(target.id)


async def abandon_branch(
    target: AgentChatSessionDocument, operation_id: str, release_store: ReleaseStore
) -> None:
    """Remove a pending branch this request holds, and its store if nothing else uses it."""

    def tombstone() -> bool:
        result = store.sessions_collection().update_one(
            {
                "_id": target.id,
                "branch.status": "pending",
                "branch.operation_id": operation_id,
                **store.LIVE,
            },
            {"$set": {"deleted_at": now()}},
        )
        return bool(result.matched_count)

    if await asyncio.to_thread(tombstone):
        await settle_store(target.username, store.store_of(target), release_store)


def expired_pending(username: str) -> list[AgentChatSessionDocument]:
    """Pending branches whose request lease is over."""
    return store.find_limited(
        {
            "username": username,
            "branch.status": "pending",
            **store.LIVE,
            "$or": [
                {"branch.lease_expires_at": None},
                {"branch.lease_expires_at": {"$lte": now()}},
            ],
        }
    )


def _requested_as(doc: AgentChatSessionDocument, source_session_id: str, entry_id: str) -> bool:
    """Whether ``doc`` was branched by a request for ``source_session_id`` at ``entry_id``."""
    return (
        doc.branch is not None
        and doc.branch.source_session_id == source_session_id
        and doc.branch.source_entry_id == entry_id
    )


def _same_branch(
    doc: AgentChatSessionDocument, source: AgentChatSessionDocument, entry_id: str
) -> bool:
    """Whether ``doc`` is the branch of ``source`` at ``entry_id``, in the source's store."""
    return (
        doc.branch is not None
        and doc.branch.source_session_id == source.session_id
        and doc.branch.source_entry_id == entry_id
        and doc.branch.source_conversation_id == source.conversation_id
        and store.store_of(doc) == store.store_of(source)
    )
