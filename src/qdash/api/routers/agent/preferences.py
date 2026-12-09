"""Agent preference routes: the user's chat instructions, and what the chat model is told."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from qdash.api.dependencies import get_user_repository
from qdash.api.lib.auth import get_current_active_user
from qdash.api.schemas.agent_preferences import (
    AgentPreferences,
    AgentPreferencesUpdate,
    AgentSkillList,
    AgentSystemPrompt,
)
from qdash.api.schemas.auth import User
from qdash.api.services import pi_chat
from qdash.repository import MongoUserRepository

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/preferences",
    response_model=AgentPreferences,
    summary="Get the current user's Agent preferences",
    operation_id="getAgentPreferences",
)
def get_agent_preferences(
    current_user: Annotated[User, Depends(get_current_active_user)],
    users: Annotated[MongoUserRepository, Depends(get_user_repository)],
) -> AgentPreferences:
    """The instructions this user added to their chats."""
    user = users.find_by_username(current_user.username)
    return AgentPreferences(instructions=(user.agent_instructions or "") if user else "")


@router.put(
    "/preferences",
    response_model=AgentPreferences,
    summary="Update the current user's Agent preferences",
    operation_id="updateAgentPreferences",
)
def update_agent_preferences(
    body: AgentPreferencesUpdate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    users: Annotated[MongoUserRepository, Depends(get_user_repository)],
) -> AgentPreferences:
    """Replace this user's chat instructions; an empty text clears them."""
    user = users.find_by_username(current_user.username)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    text = body.instructions.strip()
    user.agent_instructions = text or None
    users.save(user)
    return AgentPreferences(instructions=text)


@router.get(
    "/system-prompt",
    response_model=AgentSystemPrompt,
    summary="Show what QDash tells the chat model",
    operation_id="getAgentSystemPrompt",
)
async def get_agent_system_prompt(
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> AgentSystemPrompt:
    """QDash's chat system prompt and this user's instructions as appended to it (read-only)."""
    try:
        result = await pi_chat.system_prompt(current_user.username)
    except Exception as exc:
        logger.warning("system prompt unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="The Agent runtime is not reachable") from exc
    return AgentSystemPrompt(**result)


@router.get(
    "/skills",
    response_model=AgentSkillList,
    summary="List the skills a chat message can invoke",
    operation_id="listAgentSkills",
)
async def list_agent_skills(
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> AgentSkillList:
    """Skills loaded by the Agent runtime; a message starting ``/skill:<name>`` runs one."""
    try:
        result = await pi_chat.skills()
    except Exception as exc:
        logger.warning("skills unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="The Agent runtime is not reachable") from exc
    return AgentSkillList(**result)
