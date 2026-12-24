"""The Agent chat a post-run triage runs in: one turn, persisted like any chat of its user.

The turn goes through the same pipeline as a chat the user types (``chat.turn_runs``), so
it is saved and viewable in the Agent Chat UI. The user's access token only authenticates the
turn; it is never stored or put in the prompt. A read-only turn is offered no QDash write tool
by the runtime, so it can never dispatch a measurement.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from qdash.agent.config import load_agent_config

if TYPE_CHECKING:
    from qdash.agent.config import ModelConfig
    from qdash.agent.contracts import ChatThinkingLevel
    from qdash.datamodel.execution_triage import ExecutionTriageToolStep
    from qdash.repository.run_dispatch import RunRecord

logger = logging.getLogger("uvicorn.app")


@dataclass(frozen=True)
class TriageChat:
    """One triage turn to run in a chat of ``username``."""

    username: str
    project_id: str
    session_id: str
    chip_id: str
    message: str
    opening: str
    access_token: str = field(repr=False)
    # The runtime offers no QDash write tool to the turn, so it can never measure.
    read_only: bool = False
    # An explicit planner, run as given; unset picks the first available chat model.
    model: ModelConfig | None = None
    # Unset keeps the planner's configured reasoning effort.
    thinking: ChatThinkingLevel | None = None


@dataclass(frozen=True)
class TriageChatResult:
    """A triage turn's answer, with its usage and the evidence it worked from."""

    answer: str
    # The runtime's turn usage (input_tokens, output_tokens, total_tokens, ...), when reported.
    usage: dict[str, Any] | None = None
    # The turn's tool calls in order, bounded and with secrets redacted.
    tool_trace: list[ExecutionTriageToolStep] = field(default_factory=list)
    # What qdash_build_execution_triage_context returned, when it ran and the runtime sent it.
    triage_context: dict[str, Any] | None = None
    # The last report of qdash_submit_triage_report the turn accepted, as submitted (JSON);
    # unset when the Agent submitted none. The services validate it again, whatever runner
    # produced it.
    triage_report: dict[str, Any] | None = None
    # Every tool call the turn started, also those past the steps tool_trace keeps; unset
    # means len(tool_trace).
    tool_call_count: int | None = None


# A runner may return the bare answer (a test double, an older runner) or a full result.
TriageChatRunner = Callable[[TriageChat], Awaitable[str | TriageChatResult]]


def triage_chat_result(outcome: str | TriageChatResult) -> TriageChatResult:
    """A runner's outcome as a result: a bare answer reports no usage."""
    return outcome if isinstance(outcome, TriageChatResult) else TriageChatResult(answer=outcome)


def create_chat_session(username: str, session_id: str, run: RunRecord) -> None:
    # Not a task chat (no taskName) or an investigation; the extra keys name the run.
    create_triage_chat_session(
        username,
        session_id,
        title=f"Triage: {run.run_name or run.run_id}",
        context={"kind": "run_triage", "runId": run.run_id, "chipId": run.chip_id},
    )


def create_triage_chat_session(
    username: str, session_id: str, *, title: str, context: dict[str, Any]
) -> None:
    """Create the chat of ``username`` a triage turn runs in, titled and tagged by ``context``."""
    from qdash.api.schemas.agent_chat_session import (
        AgentChatContext,
        CreateAgentChatSessionRequest,
    )
    from qdash.api.services.agent.chat.service import AgentChatSessionService

    AgentChatSessionService().create_session(
        username=username,
        request=CreateAgentChatSessionRequest(
            session_id=session_id,
            title=title[:80],
            context=AgentChatContext.model_validate(context),
        ),
    )


async def run_triage_chat(chat: TriageChat) -> TriageChatResult:
    """Run one triage turn through the chat pipeline, persisted like any chat; its answer and usage.

    Raises RuntimeError with the runtime's error when the turn ends without an answer.
    """
    from qdash.agent.config import NoChatModelAvailableError, select_chat_model
    from qdash.agent.contracts import ChatRequest
    from qdash.agent.contracts.models import ChatTurnStart
    from qdash.api.services.agent import pi_chat
    from qdash.api.services.agent.chat import turn_runs as chat_turn_runs
    from qdash.api.services.agent.chat.transcript import transcript_digest
    from qdash.api.services.triage_tool_trace import ToolTrace
    from qdash.datamodel.triage_report import submitted_triage_report
    from qdash.repository.agent_chat_session import AgentChatMessage

    config = load_agent_config()
    available: set[tuple[str, str]] | None = None
    # An explicit choice is never switched, so only a turn without one asks the runtime.
    if chat.model is None and config.chat_models:
        try:
            available = await pi_chat.available_chat_models()
        except Exception as exc:
            logger.warning("chat model availability unavailable: %s", exc)
    try:
        chat_config = config.model_copy(
            update={"model": select_chat_model(config, chat.model, available)}
        )
    except NoChatModelAvailableError as exc:
        raise RuntimeError(str(exc)) from exc
    request = ChatRequest(
        message=chat.message,
        session_id=chat.session_id,
        request_id=uuid4().hex,
        chip_id=chat.chip_id,
        thinking_level=chat.thinking,
        turn_start=ChatTurnStart(
            index=0,
            digest=transcript_digest([AgentChatMessage(role="user", content=chat.message)]),
        ),
    )
    auth = pi_chat.QDashAuth(access_token=chat.access_token, project_id=chat.project_id)
    # Also the turn's evaluation recorder, to read each qcal_evaluate verdict; it stores none.
    # Only a turn that may retry (one with a recovery session) can resolve a qubit by a retry.
    trace = ToolTrace(secrets=(chat.access_token,), allow_retry_resolution=not chat.read_only)

    def source(current: ChatRequest) -> Any:
        return pi_chat.stream(
            current,
            chat_config,
            username=chat.username,
            auth=auth,
            opening_message=chat.opening,
            read_only=chat.read_only,
            recorder=trace,
        )

    answer: str | None = None
    usage: dict[str, Any] | None = None
    error: str | None = None
    async for chunk in chat_turn_runs.stream_turn(
        request, username=chat.username, project_id=chat.project_id, source=source
    ):
        parsed = pi_chat.parse_sse(chunk)
        if parsed is None:
            continue
        name, data = parsed
        trace.apply(name, data)
        if name == "result":
            answer = "\n\n".join(
                str(block.get("content"))
                for block in data.get("blocks", [])
                if isinstance(block, dict) and block.get("type") == "text" and block.get("content")
            )
            reported = data.get("usage")
            usage = reported if isinstance(reported, dict) else None
        elif name == "error":
            error = str(data.get("detail") or "Agent runtime error")
    if answer is None:
        raise RuntimeError(error or "The Agent turn ended without an answer")
    return TriageChatResult(
        answer=answer,
        usage=usage,
        tool_trace=trace.steps,
        triage_context=trace.triage_context,
        # As submitted, not with the read model's defaults filled in, so the services check
        # the same bytes the trace accepted.
        triage_report=(
            submitted_triage_report(trace.triage_report)
            if trace.triage_report is not None
            else None
        ),
        tool_call_count=trace.call_count,
    )


__all__ = [
    "TriageChat",
    "TriageChatResult",
    "TriageChatRunner",
    "create_chat_session",
    "create_triage_chat_session",
    "run_triage_chat",
    "triage_chat_result",
]
