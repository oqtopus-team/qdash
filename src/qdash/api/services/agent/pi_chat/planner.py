"""One-off planner turns in throwaway runtime conversations (forum replies, completions)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from qdash.agent.prompts.task_chat import build_language_instruction
from qdash.api.services.agent.pi_chat.config import thinking_level
from qdash.api.services.agent.pi_chat.runtime import delete_runtime_session_state
from qdash.api.services.agent.pi_chat.streaming import parse_sse, stream_payload

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from qdash.agent.config import AgentConfig
    from qdash.api.services.agent.chat_types import JsonObject, RuntimeChatPayload
    from qdash.api.services.agent.pi_chat.config import QDashAuth


def _thread_transcript(history: list[dict[str, str]]) -> str:
    lines = []
    for message in history:
        who = "AI" if message.get("role") == "assistant" else "User"
        content = (message.get("content") or "").strip()
        if content:
            lines.append(f"[{who}] {content}")
    return "\n\n".join(lines) or "(no earlier posts)"


async def thread_reply(
    *,
    username: str,
    auth: QDashAuth,
    config: AgentConfig,
    scope: str,
    instruction: str,
    history: list[dict[str, str]],
    user_message: str,
) -> AsyncGenerator[str | JsonObject, None]:
    """One planner turn that answers the latest post of a thread.

    Yields the runtime's SSE events for progress (tool calls, thinking) as
    strings, then the final blocks result as a dict. The turn runs in a
    throwaway conversation whose state is removed afterwards; the thread
    itself is the memory, passed in as ``history``. When the runtime fails,
    its error event is yielded and no dict follows.
    """
    conversation_id = f"{scope}-{uuid.uuid4().hex}"
    opening = (
        f"{instruction}\n\n{build_language_instruction(config)}\n\n"
        f"## Thread so far\n\n{_thread_transcript(history)}\n\n"
        f"## Latest post to answer\n\n{user_message}"
    )
    payload: RuntimeChatPayload = {
        "owner_id": username,
        "conversation_id": conversation_id,
        "request_id": uuid.uuid4().hex,
        "message": user_message,
        "initial_message": opening,
        "model": {"provider": config.model.provider, "name": config.model.name},
        "thinking_level": thinking_level(config),
    }
    result: JsonObject | None = None
    try:
        async for sse in stream_payload(payload, step="run_chat", auth=auth):
            parsed = parse_sse(sse)
            if parsed is not None and parsed[0] == "result":
                result = parsed[1]
                continue
            if parsed is not None and parsed[0] == "status" and parsed[1].get("step") == "complete":
                # The caller reports completion once the reply is saved.
                continue
            yield sse
    finally:
        await delete_runtime_session_state(username, conversation_id)
    if result is not None:
        yield result


async def complete_once(
    *,
    username: str,
    auth: QDashAuth,
    config: AgentConfig,
    scope: str,
    prompt: str,
) -> str:
    """One planner turn on ``prompt`` with no history; returns the answer text.

    Raises RuntimeError with the runtime's error detail when the turn fails.
    """
    conversation_id = f"{scope}-{uuid.uuid4().hex}"
    payload: RuntimeChatPayload = {
        "owner_id": username,
        "conversation_id": conversation_id,
        "request_id": uuid.uuid4().hex,
        "message": prompt,
        "model": {"provider": config.model.provider, "name": config.model.name},
        "thinking_level": thinking_level(config),
    }
    error: str | None = None
    result: JsonObject | None = None
    try:
        async for sse in stream_payload(payload, step="run_chat", auth=auth):
            parsed = parse_sse(sse)
            if parsed is None:
                continue
            if parsed[0] == "result":
                result = parsed[1]
            elif parsed[0] == "error":
                error = str(parsed[1].get("detail") or "Agent runtime error")
    finally:
        await delete_runtime_session_state(username, conversation_id)
    if result is None:
        raise RuntimeError(error or "Agent runtime closed the stream without a result")
    return "\n\n".join(
        str(block.get("content"))
        for block in result.get("blocks", [])
        if block.get("type") == "text" and block.get("content")
    )
