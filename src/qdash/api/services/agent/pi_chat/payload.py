"""The JSON bodies a chat turn sends the Pi Agent Runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_chat.runtime_target import RuntimeTarget
from qdash.api.services.agent.pi_chat.config import thinking_level

if TYPE_CHECKING:
    from qdash.agent.config import AgentConfig
    from qdash.agent.contracts import ChatRequest
    from qdash.agent.contracts.models import ApprovalDecision, ChatTurnStart
    from qdash.api.services.agent.chat_types import (
        ApprovalPayload,
        ChatTurnStartDict,
        RuntimeChatPayload,
        RuntimeTargetPayload,
    )


def target_payload(session_id: str, target: RuntimeTarget | None) -> RuntimeTargetPayload:
    """The runtime fields naming where a chat lives; a chat never branched is its own store's root."""
    return (target or RuntimeTarget(session_id)).payload()


def turn_start_payload(start: ChatTurnStart) -> ChatTurnStartDict:
    """A validated turn start as the runtime and the chat exchange it."""
    return {"index": start.index, "digest": start.digest}


def user_instructions(username: str) -> str | None:
    """The user's own Agent instructions, when they set any (chat only)."""
    from qdash.repository.user import MongoUserRepository

    user = MongoUserRepository().find_by_username(username)
    return ((user.agent_instructions or "").strip() or None) if user is not None else None


def approval_payload(approval: ApprovalDecision | None) -> ApprovalPayload:
    """Forward the user's decision on a pending write operation, if any."""
    return {"approval": approval.model_dump()} if approval else {}


def request_payload(
    request: ChatRequest,
    config: AgentConfig,
    username: str,
    target: RuntimeTarget | None = None,
) -> RuntimeChatPayload:
    """The runtime body for one turn of a user's chat."""
    instructions = user_instructions(username)
    return {
        # Chat only: evaluations and forum replies are built elsewhere and stay
        # the same for everyone, so their records remain comparable.
        **({"user_instructions": instructions} if instructions is not None else {}),
        # The page the user has open, rebuilt into the prompt every turn.
        **({"page_context": request.page.model_dump()} if request.page else {}),
        "owner_id": username,
        "conversation_id": request.session_id,
        # Where the chat lives in the runtime, resolved from its stored session.
        **target_payload(request.session_id or "", target),
        "request_id": request.request_id,
        "message": request.message,
        "model": {"provider": config.model.provider, "name": config.model.name},
        # The user's choice for this turn wins over the model's configured effort.
        "thinking_level": request.thinking_level or thinking_level(config),
        # Attached with this turn's message; the runtime fills figure-evaluation
        # tools from the newest image in the conversation.
        **(
            {
                "images": [
                    {"data": image.data, "mimeType": image.mime_type} for image in request.images
                ]
            }
            if request.images
            else {}
        ),
        **approval_payload(request.approval),
        # Continue the run that ended without an answer; the message is not sent.
        **({"continue": True} if request.continue_run else {}),
        # Watch the turn ``request_id`` started again; nothing is sent.
        **({"reattach": True} if request.reattach else {}),
        # Where the turn starts in the saved transcript, reported to the user's other windows.
        **(
            {"turn_start": turn_start_payload(request.turn_start)}
            if request.turn_start and not request.reattach
            else {}
        ),
    }
