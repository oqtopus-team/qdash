"""A chat's model context in the Pi Agent Runtime: its size, a manual compaction, a handoff.

The runtime reads the context and writes the handoff brief without a writer on
the chat's store, so both also answer while a turn runs; a compaction holds the
store and is refused while anything else does.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, NotRequired, TypedDict, TypeVar

import httpx
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from qdash.agent.config import (
    NoChatModelAvailableError,
    load_agent_config,
    select_chat_model,
)
from qdash.api.lib.errors import (
    AppError,
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    ValidationError,
)
from qdash.api.schemas.agent_chat_context import (
    AgentChatCompactResponse,
    AgentChatContextResponse,
    AgentChatHandoffResponse,
)
from qdash.api.services.agent.pi_chat.catalog import available_chat_models
from qdash.api.services.agent.pi_chat.config import RUNTIME_URL, runtime_headers
from qdash.api.services.agent.pi_chat.payload import target_payload

if TYPE_CHECKING:
    from qdash.agent.config import ModelConfig
    from qdash.api.services.agent.agent_chat.runtime_target import RuntimeTarget
    from qdash.api.services.agent.chat_types import RuntimeModelRef
    from qdash.api.services.agent.pi_chat.config import QDashAuth

logger = logging.getLogger(__name__)

_ResponseT = TypeVar("_ResponseT", bound=BaseModel)

# Reading the context opens the store only; compacting and handing off ask the model.
CONTEXT_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)
MODEL_CALL_TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)


async def default_chat_model() -> ModelConfig | None:
    """The model a chat without a choice runs, which the runtime uses only for a new chat.

    None when no chat model is available; the runtime then reports no model.
    """
    config = await asyncio.to_thread(load_agent_config)
    available: set[tuple[str, str]] | None = None
    if config.chat_models:
        try:
            available = await available_chat_models()
        except Exception:
            # As for a chat turn: every configured model is kept when the runtime cannot say.
            logger.warning("chat model availability unavailable", exc_info=True)
    try:
        return select_chat_model(config, None, available)
    except NoChatModelAvailableError:
        return None


class RuntimeContextPayload(TypedDict):
    """The runtime body of a context, compaction, or handoff request."""

    owner_id: str
    conversation_id: str
    store_session_id: str
    store_conversation_id: NotRequired[str]
    store_generation: NotRequired[str]
    model: NotRequired[RuntimeModelRef]
    instructions: NotRequired[str]
    goal: NotRequired[str]


def _payload(
    username: str,
    session_id: str,
    target: RuntimeTarget,
    model: ModelConfig | None,
) -> RuntimeContextPayload:
    payload: RuntimeContextPayload = {
        "owner_id": username,
        "conversation_id": session_id,
        **target_payload(session_id, target),
    }
    if model is not None:
        payload["model"] = {"provider": model.provider, "name": model.name}
    return payload


def _refusal(status_code: int, detail: str) -> AppError:
    """The application error for a runtime's refusal, with its public message."""
    if status_code == httpx.codes.BAD_REQUEST:
        return ValidationError(detail)
    if status_code == httpx.codes.NOT_FOUND:
        return NotFoundError(detail)
    if status_code == httpx.codes.CONFLICT:
        return ConflictError(detail)
    if status_code == httpx.codes.UNPROCESSABLE_ENTITY:
        return ValidationError(detail, status_code=422)
    return ExternalDependencyError(detail, status_code=502)


_REFUSALS = {
    "busy": "The chat is answering. Try again when it has finished.",
    "store_busy": "Another branch of this chat is busy. Try again in a moment.",
    "awaiting_user": (
        "The chat is waiting for your answer or approval. Respond to it before compacting."
    ),
    "empty_conversation": "The chat has nothing to hand off yet.",
    "no_model": "The chat's model is not available in the Agent runtime.",
    "model_failed": "The model could not write the brief. Try again.",
    "compaction_failed": "Summarizing the chat failed. Try again.",
    "stale_store": "This chat changed in another window. Reload it and try again.",
    "conversation_not_found": "The chat's conversation was not found.",
}


async def _post(
    path: str,
    payload: RuntimeContextPayload,
    response_model: type[_ResponseT],
    *,
    auth: QDashAuth,
    client_timeout: httpx.Timeout,
) -> _ResponseT:
    try:
        async with httpx.AsyncClient(timeout=client_timeout, trust_env=False) as client:
            response = await client.post(
                f"{RUNTIME_URL}{path}",
                headers={**runtime_headers(), **auth.headers()},
                json=payload,
            )
    except httpx.HTTPError as exc:
        logger.warning("Agent runtime %s failed", path, exc_info=True)
        raise ExternalDependencyError("The Agent runtime is not reachable") from exc
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code == httpx.codes.OK:
        try:
            return response_model.model_validate(body)
        except PydanticValidationError as exc:
            logger.warning("Agent runtime %s answered an invalid body", path)
            raise ExternalDependencyError(
                "The Agent runtime answered unexpectedly", status_code=502
            ) from exc
    reason = body.get("reason") if isinstance(body, dict) else None
    detail = _REFUSALS.get(reason) if isinstance(reason, str) else None
    if detail is None:
        logger.warning("Agent runtime answered HTTP %s to %s", response.status_code, path)
        detail = (
            "The request was not accepted by the Agent runtime"
            if response.status_code < httpx.codes.INTERNAL_SERVER_ERROR
            else "The Agent runtime failed the request"
        )
    raise _refusal(response.status_code, detail)


async def runtime_context(
    username: str,
    session_id: str,
    target: RuntimeTarget,
    *,
    auth: QDashAuth,
    model: ModelConfig | None,
) -> AgentChatContextResponse:
    """How full the chat's model context is; an empty context for a chat with no turn yet."""
    return await _post(
        "/chat/context",
        _payload(username, session_id, target, model),
        AgentChatContextResponse,
        auth=auth,
        client_timeout=CONTEXT_TIMEOUT,
    )


async def compact_runtime_context(
    username: str,
    session_id: str,
    target: RuntimeTarget,
    *,
    auth: QDashAuth,
    model: ModelConfig | None,
    instructions: str | None,
) -> AgentChatCompactResponse:
    """Compact the chat's context now, focused on ``instructions``.

    Raises ``ConflictError`` while the chat or a branch of it runs a turn, or
    while the chat waits for the user's answer or approval.
    """
    payload = _payload(username, session_id, target, model)
    if instructions is not None and instructions != "":
        payload["instructions"] = instructions
    return await _post(
        "/chat/compact",
        payload,
        AgentChatCompactResponse,
        auth=auth,
        client_timeout=MODEL_CALL_TIMEOUT,
    )


async def runtime_handoff(
    username: str,
    session_id: str,
    target: RuntimeTarget,
    *,
    auth: QDashAuth,
    model: ModelConfig | None,
    goal: str | None,
) -> AgentChatHandoffResponse:
    """A brief that continues the chat in a new one, focused on ``goal``; the chat is unchanged."""
    payload = _payload(username, session_id, target, model)
    if goal is not None and goal != "":
        payload["goal"] = goal
    return await _post(
        "/chat/handoff",
        payload,
        AgentChatHandoffResponse,
        auth=auth,
        client_timeout=MODEL_CALL_TIMEOUT,
    )
