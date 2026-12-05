"""What the Pi Agent Runtime offers a chat: its system prompt, skills, and chat models."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from qdash.api.services.pi_chat.config import RUNTIME_URL, runtime_headers
from qdash.api.services.pi_chat.payload import user_instructions

if TYPE_CHECKING:
    from qdash.api.services.chat_types import JsonObject


async def system_prompt(username: str) -> JsonObject:
    """The runtime's system prompt for this user's chats, with their own section."""
    instructions = user_instructions(username)
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        response = await client.post(
            f"{RUNTIME_URL}/system-prompt",
            json={"user_instructions": instructions} if instructions is not None else {},
            headers=runtime_headers(),
        )
        response.raise_for_status()
        result: JsonObject = response.json()
        return result


async def skills() -> JsonObject:
    """The skills the runtime has loaded, which a chat message invokes as ``/skill:<name>``."""
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        response = await client.get(f"{RUNTIME_URL}/skills", headers=runtime_headers())
        response.raise_for_status()
        result: JsonObject = response.json()
        return result


async def available_chat_models() -> set[tuple[str, str]]:
    """The ``(provider, name)`` of every chat model whose credential the runtime has.

    The agent runtime holds the model credentials, so it alone decides; the API never
    reads them. The answer carries model names and a flag only, never a key.
    """
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        response = await client.get(f"{RUNTIME_URL}/chat-models", headers=runtime_headers())
        response.raise_for_status()
        entries = response.json().get("chat_models")
    if not isinstance(entries, list):
        msg = "The agent runtime's chat model list is malformed"
        raise TypeError(msg)
    return {
        (entry["provider"], entry["name"])
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("available") is True
        and isinstance(entry.get("provider"), str)
        and isinstance(entry.get("name"), str)
    }
