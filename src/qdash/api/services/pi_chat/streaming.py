"""Chat turns streamed from the Pi Agent Runtime and relayed as QDash's SSE.

The runtime decides what the chat shows of a turn and streams it in the
presentation contract (``qdash.agent.contracts.presentation``); the API validates
and relays it as QDash's SSE (``runtime_presentation``), or maps an older
runtime's plain NDJSON (``pi_runtime_legacy``). Pi owns its durable execution
state; MongoDB owns the user-facing session metadata and rendered messages.
"""

from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Protocol

import httpx

from qdash.agent.contracts.presentation import PRESENTATION_ACCEPT
from qdash.agent.prompts.task_chat import build_language_instruction
from qdash.api.lib.sse import sse_event
from qdash.api.services.pi_chat.config import REQUEST_TIMEOUT, RUNTIME_URL, runtime_headers
from qdash.api.services.pi_chat.payload import request_payload
from qdash.api.services.pi_chat.runtime import ensure_agent_session
from qdash.api.services.pi_runtime_legacy import translate
from qdash.api.services.runtime_presentation import (
    STREAM_LOST,
    bounded_lines,
    presentation_version,
    relay,
)
from qdash.api.services.task_chat_opening import collect_task_figures, task_opening_context

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from qdash.agent.config import AgentConfig
    from qdash.agent.contracts import ChatRequest, TaskContextBundle
    from qdash.api.services.agent_chat import RuntimeTarget
    from qdash.api.services.chat_types import JsonObject, RuntimeChatPayload
    from qdash.api.services.pi_chat.config import QDashAuth

logger = logging.getLogger(__name__)


class EvaluationRecorder(Protocol):
    """Where the evaluations a chat turn's planner makes are stored."""

    def record(self, record: JsonObject, call: str | None = None) -> dict[str, str] | None:
        """Store one evaluation record; return its ids, or None when it was not stored.

        ``call`` names the tool call within the turn by its result's durable entry,
        the same way in every stream of the turn, so storing it again from a
        reattached stream stores nothing new. A turn's recorder stores nothing
        without it.
        """
        ...

    def finish(self, answer: str) -> None:
        """The turn's final answer, kept with the evaluations it made."""
        ...


async def stream(
    request: ChatRequest,
    config: AgentConfig,
    *,
    username: str,
    auth: QDashAuth,
    task: TaskContextBundle | None = None,
    images_sent: JsonObject | None = None,
    recorder: EvaluationRecorder | None = None,
    opening_message: str | None = None,
    target: RuntimeTarget | None = None,
    read_only: bool = False,
) -> AsyncGenerator[str, None]:
    """Proxy one chat turn through the Pi Agent Runtime as SSE events.

    With ``task``, the turn belongs to a chat about one task result: a new
    conversation opens with the result's context and figures (the runtime
    attaches them only when the conversation is new, ahead of the user's
    message), and the final result reports which figures were sent.
    ``opening_message`` (an investigation's logs and instructions) likewise
    replaces the first message of a new conversation only; later turns are
    sent as typed.

    ``read_only`` has the runtime offer no QDash write tool for the turn: no reviewed
    write (even approved) and no session-granted write (even in an ``auto`` agent
    session), so the turn can never dispatch a measurement.
    """
    if request.session_id is None or request.session_id == "":
        yield sse_event(
            "error",
            {"step": "init", "detail": "session_id is required by the Pi chat backend"},
        )
        return

    payload = request_payload(request, config, username, target)
    if read_only:
        payload["read_only"] = True
    extra_result: JsonObject | None = None
    if request.reattach:
        # The turn already carries its opening context; nothing new is sent.
        pass
    elif opening_message is not None:
        try:
            await ensure_agent_session(username, request.session_id)
        except Exception:
            logger.exception("Failed to ensure persisted Pi chat session")
            yield sse_event(
                "error",
                {"step": "init", "detail": "Could not persist the chat session"},
            )
            return
        payload["initial_message"] = opening_message
    elif task is not None:
        try:
            await ensure_agent_session(username, request.session_id)
        except Exception:
            logger.exception("Failed to ensure persisted Pi chat session")
            yield sse_event(
                "error",
                {"step": "init", "detail": "Could not persist the chat session"},
            )
            return
        # The runtime puts this before the user's message on a new conversation,
        # once it has expanded a `/skill:<name>` command the message starts with.
        payload["initial_context"] = task_opening_context(
            bundle=task,
            config=config,
            language_instruction=build_language_instruction(config),
        )
        payload["initial_images"] = collect_task_figures(task)
        extra_result = {"images_sent": images_sent or {}}

    async for event in stream_payload(
        payload, step="run_chat", auth=auth, extra_result=extra_result, recorder=recorder
    ):
        yield event


async def stream_payload(
    payload: RuntimeChatPayload,
    *,
    step: str,
    auth: QDashAuth,
    extra_result: JsonObject | None = None,
    recorder: EvaluationRecorder | None = None,
) -> AsyncGenerator[str, None]:
    """POST one turn to the runtime and relay its stream as SSE.

    Shared by chat and analysis: the two differ only in how the payload is built
    and what they attach to the final result. The runtime is asked for the
    presentation contract; a runtime that answers with plain NDJSON is read
    through the legacy adapter.
    """
    try:
        headers = {**runtime_headers(), **auth.headers(), "Accept": PRESENTATION_ACCEPT}
        async with AsyncExitStack() as stack:
            # trust_env=False: the runtime is an internal service, so an ambient
            # HTTP(S)_PROXY must not be applied to it.
            client = await stack.enter_async_context(
                httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False)
            )
            response = await stack.enter_async_context(
                client.stream("POST", f"{RUNTIME_URL}/chat", headers=headers, json=payload)
            )
            if response.status_code != httpx.codes.OK:
                await response.aread()
                detail = _status_detail(response)
                error: dict[str, str] = {"step": step, "detail": detail}
                code = _status_code(response)
                if code is not None:
                    error["code"] = code
                yield sse_event("error", error)
                return

            version = presentation_version(response.headers.get("content-type"))
            if version == -1:
                logger.warning("Pi agent runtime answered an unsupported presentation version")
                yield sse_event(
                    "error",
                    {
                        "step": step,
                        "detail": "Agent runtime sent an unsupported presentation version",
                    },
                )
                return
            if version is None:
                # An older runtime ignored the Accept header and sent plain NDJSON.
                events = translate(
                    response.aiter_lines(), extra_result=extra_result, step=step, recorder=recorder
                )
            else:
                events = relay(
                    bounded_lines(response.aiter_text()),
                    extra_result=extra_result,
                    step=step,
                    recorder=recorder,
                )
            async for event in events:
                yield event
    except httpx.HTTPError as exc:
        # The connection to the runtime failed or dropped: the turn may still run
        # there, so the chat reattaches instead of reporting a failed answer.
        logger.exception("Pi agent runtime request failed")
        yield sse_event(
            "error",
            {"step": step, "detail": f"Agent runtime error: {exc}", "code": STREAM_LOST},
        )
    except RuntimeError:
        logger.exception("Pi agent runtime authentication is not configured")
        yield sse_event(
            "error",
            {"step": step, "detail": "Agent runtime authentication is not configured"},
        )


# SSE ``error`` codes the chat acts on. ``stream_lost`` (``STREAM_LOST``): the stream to the runtime
# failed or ended before the turn did, so the turn may still be running and the
# chat reattaches with ``reattach``. ``turn_not_found``: a reattach named a turn
# the runtime has no record of. ``turn_boundary_unknown``: a reattach named an
# ended turn whose end the store does not settle yet, so the chat tries again.
# Other codes come from the runtime's own errors.
TURN_NOT_FOUND = "turn_not_found"
TURN_BOUNDARY_UNKNOWN = "turn_boundary_unknown"


def _status_code(response: httpx.Response) -> str | None:
    """The ``error`` code of a non-200 from the runtime the chat acts on, if any."""
    if response.status_code in (httpx.codes.NOT_FOUND, httpx.codes.CONFLICT):
        try:
            body = response.json()
        except ValueError:
            body = None
        reason = body.get("reason") if isinstance(body, dict) else None
        if response.status_code == httpx.codes.NOT_FOUND and reason == TURN_NOT_FOUND:
            return TURN_NOT_FOUND
        if response.status_code == httpx.codes.CONFLICT and reason == TURN_BOUNDARY_UNKNOWN:
            return TURN_BOUNDARY_UNKNOWN
    if response.status_code in (
        httpx.codes.BAD_GATEWAY,
        httpx.codes.SERVICE_UNAVAILABLE,
        httpx.codes.GATEWAY_TIMEOUT,
    ):
        return STREAM_LOST
    return None


def _status_detail(response: httpx.Response) -> str:
    """Explain a non-200 from the runtime."""
    if response.status_code == httpx.codes.CONFLICT:
        # A refused continue says why (nothing to continue, waiting for the user).
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("reason") and isinstance(body.get("error"), str):
            return str(body["error"])
        return "Another request is already running for this conversation"
    if response.status_code == httpx.codes.NOT_FOUND:
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and isinstance(body.get("error"), str):
            return str(body["error"])
    if response.status_code == httpx.codes.BAD_REQUEST:
        # The runtime rejects models missing from chat.yaml / evaluation.yaml.
        try:
            return str(response.json().get("error", response.text))
        except ValueError:
            return response.text
    return f"Agent runtime returned HTTP {response.status_code}"


def parse_sse(chunk: str) -> tuple[str, JsonObject] | None:
    """The (event, data) of one SSE chunk this module produced, or None for comments."""
    name: str | None = None
    data: str | None = None
    for line in chunk.strip().splitlines():
        if line.startswith("event: "):
            name = line[len("event: ") :]
        elif line.startswith("data: "):
            data = line[len("data: ") :]
    if name is None or data is None:
        return None
    try:
        parsed = json.loads(data)
    except ValueError:
        return None
    return (name, parsed) if isinstance(parsed, dict) else None
