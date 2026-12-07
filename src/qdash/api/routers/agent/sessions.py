"""Agent chat session routes: list, read, create, update, delete, and branch a chat.

A chat session here is a saved conversation with the Agent chat planner. It is
unrelated to the policy-governed local agent sessions in
``qdash.api.routers.agent_session`` (``/agent-sessions``), which record a local
agent's calibration actions, candidates, and audit trail.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response  # noqa: TC002 - FastAPI resolves annotations
from fastapi.security import (
    HTTPAuthorizationCredentials,  # noqa: TC002 - FastAPI resolves annotations
)

from qdash.api.dependencies import (
    get_agent_chat_session_service,
    get_agent_chat_share_service,
)
from qdash.api.lib.auth import bearer_scheme, get_current_active_user
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context,
    get_project_id_from_header,
)
from qdash.api.schemas.agent_chat_session import (
    AgentChatSessionResponse,
    CreateAgentChatBranchRequest,
    CreateAgentChatSessionRequest,
    ListAgentChatSessionsResponse,
    UpdateAgentChatSessionRequest,
)
from qdash.api.schemas.auth import User
from qdash.api.services import pi_chat
from qdash.api.services.agent_chat import (
    AgentChatSessionService,
    ForkedBranch,
    ReleaseStore,
    RuntimeTarget,
    StopChat,
    StopOutcome,
)
from qdash.api.services.agent_chat_share_service import AgentChatShareService

router = APIRouter()
logger = logging.getLogger(__name__)


def _store_release(username: str, *, attempts: int) -> ReleaseStore:
    """Remove a store no session of the user uses any more, stopping deleted chats' turns."""

    async def release(
        store: str, generation: str, deleted_chats: list[tuple[str, RuntimeTarget]]
    ) -> bool:
        return await pi_chat.remove_runtime_store(
            username, store, generation, deleted_chats, attempts=attempts
        )

    return release


def _deleted_chat_stopper(username: str, auth: pi_chat.QDashAuth) -> StopChat:
    """Stop exactly one deleted chat's turn, and the work its store kept for it from
    before a restart, reporting whether the runtime confirmed it."""

    async def stop(session_id: str, target: RuntimeTarget) -> StopOutcome:
        return await pi_chat.abort_runtime_turn(username, session_id, target, stored_with=auth)

    return stop


@router.get(
    "/chat/sessions",
    summary="List the current user's chat sessions",
    operation_id="listAgentChatSessions",
    response_model=ListAgentChatSessionsResponse,
)
async def list_agent_chat_sessions(
    current_user: Annotated[User, Depends(get_current_active_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
) -> ListAgentChatSessionsResponse:
    """Return all persisted chat sessions owned by the current user.

    First cleans up, best effort, what failed requests of the user left: a
    branch still pending after its request's lease, and a deleted chat's store
    the runtime could not remove yet.
    """
    username = current_user.username
    try:
        await service.reclaim(
            username=username,
            release_store=_store_release(username, attempts=1),
            stop_chat=_deleted_chat_stopper(
                username,
                pi_chat.QDashAuth(
                    access_token=credentials.credentials,
                    project_id=current_user.default_project_id,
                ),
            ),
        )
    except Exception:
        logger.warning("Could not clean up chat sessions of %s", username, exc_info=True)
    return await asyncio.to_thread(service.list_sessions, username=username)


@router.get(
    "/chat/sessions/{session_id}",
    summary="Get a chat session with messages",
    operation_id="getAgentChatSession",
    response_model=AgentChatSessionResponse,
)
def get_agent_chat_session(
    session_id: str,
    response: Response,
    current_user: Annotated[User, Depends(get_current_active_user)],
    project_id: Annotated[str | None, Depends(get_project_id_from_header)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
) -> AgentChatSessionResponse:
    """Return one chat session including the full message list.

    The session's ``turn`` is named only in the project it was sent from, like
    ``/chat/active``: the project the request names (``X-Project-Id``, else the
    user's default), and only one the user may read. Elsewhere it is null. As the
    reply depends on that project, no cache keeps it for a request from another.
    """
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Authorization, X-Project-Id"
    return service.get_session(
        username=current_user.username,
        session_id=session_id,
        project_id=_readable_project(current_user, project_id),
    )


def _readable_project(user: User, project_id: str | None) -> str | None:
    """The project the request is made in, if the user may read it; else None."""
    try:
        return get_project_context(user, project_id).project_id
    except HTTPException:
        return None


@router.post(
    "/chat/sessions",
    summary="Create a new chat session",
    operation_id="createAgentChatSession",
    response_model=AgentChatSessionResponse,
)
def create_agent_chat_session(
    request: CreateAgentChatSessionRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
) -> AgentChatSessionResponse:
    """Create a new chat session owned by the current user."""
    return service.create_session(username=current_user.username, request=request)


@router.patch(
    "/chat/sessions/{session_id}",
    summary="Update a chat session",
    operation_id="updateAgentChatSession",
    response_model=AgentChatSessionResponse,
)
def update_agent_chat_session(
    session_id: str,
    request: UpdateAgentChatSessionRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
) -> AgentChatSessionResponse:
    """Update title, context, or messages of an existing chat session."""
    return service.update_session(
        username=current_user.username,
        session_id=session_id,
        request=request,
    )


@router.delete(
    "/chat/sessions/{session_id}",
    summary="Delete a chat session",
    operation_id="deleteAgentChatSession",
    response_model=dict[str, bool],
)
async def delete_agent_chat_session(
    session_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
    share_service: Annotated[AgentChatShareService, Depends(get_agent_chat_share_service)],
) -> dict[str, bool]:
    """Delete a chat session owned by the current user.

    The chat's own running turn is stopped; a turn of another branch is not.
    Its runtime store and workspace are removed with the last session that uses
    them: a chat and its branches share one, so it stays while one is left.
    Snapshots of the chat shared with projects are removed with it.
    When the runtime cannot remove the store yet, the deleted chat is kept,
    hidden, and the removal is retried by deleting it again or by the next
    listing of the user's chats.
    """
    username = current_user.username
    # Only proves the user to the runtime: stopping work kept in the store opens no project data.
    auth = pi_chat.QDashAuth(
        access_token=credentials.credentials, project_id=current_user.default_project_id
    )

    async def remove_shares() -> None:
        # A deleted chat is no longer shared in any project. Removed as soon as the chat
        # is hidden, so a later failure to stop its turn or remove its store leaves no
        # readable snapshot of it.
        await asyncio.to_thread(
            share_service.delete_for_chat, username=username, session_id=session_id
        )

    await service.delete_session(
        username=username,
        session_id=session_id,
        stop_chat=_deleted_chat_stopper(username, auth),
        release_store=_store_release(username, attempts=3),
        on_hidden=remove_shares,
    )
    return {"deleted": True}


@router.post(
    "/chat/sessions/{session_id}/branches",
    summary="Branch a chat session from one of its answers",
    operation_id="branchAgentChatSession",
    response_model=AgentChatSessionResponse,
)
async def branch_agent_chat_session(
    session_id: str,
    request: CreateAgentChatBranchRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: Annotated[AgentChatSessionService, Depends(get_agent_chat_session_service)],
) -> AgentChatSessionResponse:
    """Start a new chat session from a saved answer of one of the user's chats.

    The new session continues the conversation as it was at that answer, in the
    same runtime store: it shares the chat's current workspace files, and the
    chat and its branches answer one at a time. Only a completed answer the chat
    saved with its runtime entry ID qualifies, and only while nothing runs in
    the chat or its branches. The same request again returns the same session.
    """
    username = current_user.username
    auth = pi_chat.QDashAuth(access_token=credentials.credentials, project_id=ctx.project_id)

    async def fork(
        store: str, source_conversation: str | None, entry_id: str, target: str
    ) -> ForkedBranch:
        return await pi_chat.fork_runtime_branch(
            username, store, source_conversation, entry_id, target, auth=auth
        )

    try:
        return await service.branch_session(
            username=username,
            source_session_id=session_id,
            request=request,
            project_id=ctx.project_id,
            fork=fork,
            release_store=_store_release(username, attempts=3),
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("Could not branch chat session %s", session_id, exc_info=True)
        raise HTTPException(
            status_code=502,
            detail="The Agent runtime could not create the branch; try again",
        ) from exc
