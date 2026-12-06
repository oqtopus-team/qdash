"""Agent chat share routes: read-only snapshots of a chat shared with a project."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import Response  # noqa: TC002 - FastAPI resolves annotations

from qdash.api.dependencies import get_agent_chat_share_service
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context,
    get_project_context_editor,
)
from qdash.api.schemas.agent_chat_session import (
    AgentChatShareResponse,
    AgentChatShareStatusResponse,
    AgentChatShareSummary,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.agent_chat_share_service import AgentChatShareService

router = APIRouter()

ShareServiceDep = Annotated[AgentChatShareService, Depends(get_agent_chat_share_service)]


@router.get(
    "/chat/sessions/{session_id}/share",
    summary="Get whether a chat is shared with the current project",
    operation_id="getAgentChatShareStatus",
    response_model=AgentChatShareStatusResponse,
)
def get_agent_chat_share_status(
    session_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: ShareServiceDep,
) -> AgentChatShareStatusResponse:
    """Return the snapshot of one of the caller's chats shared with the current project."""
    return service.get_status(ctx, session_id=session_id)


@router.put(
    "/chat/sessions/{session_id}/share",
    summary="Share a chat snapshot with the current project, or update it",
    operation_id="publishAgentChatShare",
    response_model=AgentChatShareSummary,
)
def publish_agent_chat_share(
    session_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor)],
    service: ShareServiceDep,
) -> AgentChatShareSummary:
    """Copy one of the caller's chats, as it is now, into a read-only project snapshot.

    The chat itself stays private. Later changes to it are not shared until this is
    called again, which replaces the snapshot and keeps its link. Tool steps, workspace
    files, figures, interactive cards and runtime identifiers are not copied. A chat with
    a running answer, or with answers from another project, is refused.
    """
    return service.publish(ctx, session_id=session_id)


@router.get(
    "/chat/shares/{share_id}",
    summary="Get a chat snapshot shared with the current project",
    operation_id="getAgentChatShare",
    response_model=AgentChatShareResponse,
)
def get_agent_chat_share(
    share_id: str,
    response: Response,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: ShareServiceDep,
) -> AgentChatShareResponse:
    """Return a read-only chat snapshot to a member of the project it is shared with."""
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Authorization, X-Project-Id"
    return service.get(ctx, share_id=share_id)


@router.delete(
    "/chat/shares/{share_id}",
    summary="Stop sharing a chat snapshot",
    operation_id="revokeAgentChatShare",
    response_model=SuccessResponse,
)
def revoke_agent_chat_share(
    share_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context)],
    service: ShareServiceDep,
) -> SuccessResponse:
    """Remove a shared snapshot: the chat's owner or a project owner may do so.

    The original chat is not changed.
    """
    return service.revoke(ctx, share_id=share_id)
