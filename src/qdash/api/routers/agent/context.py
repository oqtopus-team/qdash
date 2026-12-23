"""Agent chat context routes: how full a chat's model context is, compact it, hand it off."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from qdash.api.lib.auth import BearerCredentialsDep, CurrentUserDep
from qdash.api.lib.project import get_project_id_from_header
from qdash.api.schemas.agent_chat_context import (
    AgentChatCompactRequest,
    AgentChatCompactResponse,
    AgentChatContextResponse,
    AgentChatHandoffRequest,
    AgentChatHandoffResponse,
)
from qdash.api.schemas.auth import User
from qdash.api.services.agent import pi_chat
from qdash.api.services.agent.chat.runtime_target import ChatUnavailableError, RuntimeTarget

router = APIRouter()

ProjectIdDep = Annotated[str | None, Depends(get_project_id_from_header)]


async def _runtime_target(username: str, session_id: str) -> RuntimeTarget:
    """Where the runtime keeps the user's own chat, from its stored session only."""
    try:
        return await pi_chat.runtime_target(username, session_id)
    except ChatUnavailableError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _auth(user: User, access_token: str, project_id: str | None) -> pi_chat.QDashAuth:
    return pi_chat.QDashAuth(
        access_token=access_token, project_id=project_id or user.default_project_id
    )


@router.get(
    "/chat/sessions/{session_id}/context",
    summary="Get how full a chat session's model context is",
    operation_id="getAgentChatContext",
    response_model=AgentChatContextResponse,
)
async def get_agent_chat_context(
    session_id: str,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: ProjectIdDep,
) -> AgentChatContextResponse:
    """Return the estimated tokens of the chat's model context against the model's window.

    Read-only, also while a turn runs. A chat with no turn yet has an empty context.
    """
    target = await _runtime_target(current_user.username, session_id)
    return await pi_chat.runtime_context(
        current_user.username,
        session_id,
        target,
        auth=_auth(current_user, credentials.credentials, project_id),
        model=await pi_chat.default_chat_model(),
    )


@router.post(
    "/chat/sessions/{session_id}/compact",
    summary="Compact a chat session's model context",
    operation_id="compactAgentChatContext",
    response_model=AgentChatCompactResponse,
)
async def compact_agent_chat_context(
    session_id: str,
    request: AgentChatCompactRequest,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: ProjectIdDep,
) -> AgentChatCompactResponse:
    """Summarize the chat's earlier history now, keeping the latest messages verbatim.

    The stored transcript keeps every message; only what the model sees is summarized.
    Refused with 409 while the chat or one of its branches answers, or while the chat
    waits for the user's answer or approval.
    """
    target = await _runtime_target(current_user.username, session_id)
    return await pi_chat.compact_runtime_context(
        current_user.username,
        session_id,
        target,
        auth=_auth(current_user, credentials.credentials, project_id),
        model=await pi_chat.default_chat_model(),
        instructions=(request.instructions or "").strip() or None,
    )


@router.post(
    "/chat/sessions/{session_id}/handoff",
    summary="Write a brief that continues a chat session in a new one",
    operation_id="handoffAgentChatSession",
    response_model=AgentChatHandoffResponse,
)
async def handoff_agent_chat_session(
    session_id: str,
    request: AgentChatHandoffRequest,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: ProjectIdDep,
) -> AgentChatHandoffResponse:
    """Ask the chat's model for a handoff brief: goal, constraints, progress, and next steps.

    The chat itself is not changed. The brief is meant as the first message of a new
    chat, which the user reviews before sending.
    """
    target = await _runtime_target(current_user.username, session_id)
    return await pi_chat.runtime_handoff(
        current_user.username,
        session_id,
        target,
        auth=_auth(current_user, credentials.credentials, project_id),
        model=await pi_chat.default_chat_model(),
        goal=(request.goal or "").strip() or None,
    )
