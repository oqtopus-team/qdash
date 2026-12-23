"""Relay the agent runtime's presentation stream to the chat as SSE.

The runtime decides what the chat shows of a turn (``qdash.agent.contracts.
presentation``). The API validates every envelope and relays its ``data``
unchanged as the SSE event it names, adding only what the API owns: the
``step`` of an error, a task chat's ``extra_result`` on the final result, and
the ids of the evaluations it stores. Evaluation records reach the recorder,
never the chat.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

from qdash.agent.contracts.presentation import (
    MAX_ENVELOPE_CHARS,
    PRESENTATION_MEDIA_TYPE,
    PRESENTATION_VERSION,
    TERMINAL_EVENTS,
    PresentationEnvelope,
    PresentationError,
    parse_envelope,
)
from qdash.api.lib.sse import sse_event

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterable

    from qdash.api.services.agent.chat_types import JsonObject

logger = logging.getLogger(__name__)

# SSE ``error`` code: the stream to the runtime failed or ended before the turn
# did, so the turn may still be running and the chat reattaches.
STREAM_LOST = "stream_lost"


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


def presentation_version(content_type: str | None) -> int | None:
    """The presentation version a runtime response declares, or None for another media type.

    A response of the presentation media type without a version, or with one this
    API does not speak, is ``-1``. Both ``None`` and ``-1`` are refused.
    """
    media_type, *params = [part.strip() for part in (content_type or "").split(";")]
    if media_type.lower() != PRESENTATION_MEDIA_TYPE:
        return None
    for param in params:
        name, _, value = param.partition("=")
        if name.strip().lower() == "version":
            return PRESENTATION_VERSION if value.strip() == str(PRESENTATION_VERSION) else -1
    return -1


class EnvelopeTooLargeError(Exception):
    """A line of the runtime stream grew past ``MAX_ENVELOPE_CHARS`` without ending."""


async def bounded_lines(
    chunks: AsyncIterable[str], limit: int = MAX_ENVELOPE_CHARS
) -> AsyncGenerator[str, None]:
    """Split decoded text into lines, refusing one longer than ``limit`` before it ends."""
    buffer = ""
    async for chunk in chunks:
        buffer += chunk
        *complete, buffer = buffer.split("\n")
        for line in complete:
            if len(line) > limit:
                raise EnvelopeTooLargeError
            yield line
        if len(buffer) > limit:
            raise EnvelopeTooLargeError
    if buffer:
        yield buffer


def evaluation_for_chat(
    evaluation: Any,
    record: Any,
    recorder: EvaluationRecorder | None,
    *,
    call: str | None,
) -> dict[str, Any] | None:
    """The evaluation summary the chat shows, with the record stored and replaced by its ids."""
    if not isinstance(evaluation, dict):
        return None
    shown = {key: value for key, value in evaluation.items() if key != "record"}
    if recorder is not None and isinstance(record, dict):
        ids = recorder.record(record, call)
        if ids is not None:
            shown.update(ids)
    return shown


def _refuse(step: str, detail: str) -> str:
    return sse_event("error", {"step": step, "detail": detail})


def _chat_data(
    envelope: PresentationEnvelope,
    *,
    step: str,
    extra_result: dict[str, Any] | None,
    recorder: EvaluationRecorder | None,
) -> dict[str, Any]:
    """The SSE payload of one envelope: its ``data`` with what the API owns.

    Runs the API's side effects of ``internal`` first, in this order: an
    evaluation record is stored and its ids replace it in the shown evaluation,
    then the turn's answer reaches the recorder. Then an error gets its ``step``
    and the final result a task chat's ``extra_result``.
    """
    event = envelope.event
    data: dict[str, Any] = dict(envelope.data)
    internal = envelope.internal
    if internal is not None:
        stored = internal.evaluation_record
        if event == "tool_end" and stored is not None:
            # A result committed before this turn's message is an earlier turn's (a
            # run recovered after the runtime restarted): this turn never files it.
            data["evaluation"] = evaluation_for_chat(
                data["evaluation"],
                stored.record,
                None if stored.before_turn else recorder,
                call=f"entry:{stored.entry_id}"
                if stored.entry_id is not None and stored.entry_id != ""
                else None,
            )
        if internal.answer is not None and recorder is not None:
            recorder.finish(internal.answer)
    if event == "error":
        return {"step": step, **data}
    if event == "result":
        return {**data, **(extra_result or {})}
    return data


async def relay(
    lines: AsyncIterable[str],
    *,
    extra_result: dict[str, Any] | None = None,
    step: str = "run_chat",
    recorder: EvaluationRecorder | None = None,
) -> AsyncGenerator[str, None]:
    """Turn a runtime presentation stream into QDash SSE events.

    Every envelope is validated before anything of it is relayed; the first one
    refused ends the stream with an ``error``. Kept free of HTTP so it can be
    tested on plain strings.
    """
    try:
        async for line in lines:
            if not line.strip():
                continue
            try:
                envelope = parse_envelope(line)
            except PresentationError as exc:
                logger.warning("Refused a runtime presentation envelope: %s", exc.detail)
                yield _refuse(step, exc.detail)
                return
            if envelope.event == "keepalive":
                # An SSE comment keeps every proxy on the way to the browser from
                # timing out an idle stream.
                yield ":\n\n"
                continue
            data = _chat_data(envelope, step=step, extra_result=extra_result, recorder=recorder)
            yield sse_event(envelope.event, data)
            if envelope.event in TERMINAL_EVENTS:
                return
    except EnvelopeTooLargeError:
        logger.warning("Refused a runtime presentation envelope over the size limit")
        yield _refuse(step, "Agent runtime sent an event over the size limit")
        return

    yield sse_event(
        "error",
        {
            "step": step,
            "detail": "Agent runtime closed the stream without a result",
            "code": STREAM_LOST,
        },
    )
