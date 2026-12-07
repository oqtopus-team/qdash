"""Server-recorded chat turns: claiming one, writing its messages, and stopping it.

See ``agent_chat.merge`` for how a client save keeps the messages recorded here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from qdash.api.services.agent_chat.store import (
    VISIBLE,
    WRITE_ATTEMPTS,
    at_revision,
    sessions_collection,
)
from qdash.api.services.chat_transcript import interrupted_content, transcript_digest
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import (
    AgentChatMessage,
    AgentChatServerTurn,
    AgentChatSessionDocument,
    TurnStatus,
)


def run_bounds(messages: list[AgentChatMessage], request_id: str) -> tuple[int, int] | None:
    """Where the messages of turn ``request_id`` are: [start, end), or None."""
    tagged = [i for i, m in enumerate(messages) if m.turn_request_id == request_id]
    return (tagged[0], tagged[-1] + 1) if tagged else None


ClaimOutcome = Literal["claimed", "same_turn", "conflict", "busy", "gone"]


def _interrupted(messages: list[AgentChatMessage], request_id: str) -> list[AgentChatMessage]:
    """``messages`` with the progress turn ``request_id`` saved marked interrupted."""
    out: list[AgentChatMessage] = []
    for m in messages:
        content = (
            interrupted_content(m.content)
            if m.turn_request_id == request_id and m.role == "assistant"
            else None
        )
        out.append(m if content is None else m.model_copy(update={"content": content}))
    return out


def claim_turn(
    username: str,
    session_id: str,
    *,
    request_id: str,
    project_id: str | None,
    start_index: int,
    digest: str,
    user_message: AgentChatMessage | None,
    replace_running: bool = False,
) -> ClaimOutcome:
    """Record that turn ``request_id`` starts, before anything is sent to the runtime.

    The saved chat must hold the start the client sent the turn from: the
    ``start_index`` messages before it, whose digest with the turn's own message
    (``user_message``, None for a continue) is ``digest``. The chat then becomes
    those messages and the user's message, which the server saves itself, and
    the turn its recorded turn. ``conflict``: the saved chat differs (a stale
    window, or a save still on its way); nothing is written. ``same_turn``: the
    turn was recorded before (a retried request). ``busy``: another recorded turn
    still runs; with ``replace_running`` (the caller found that it no longer runs,
    for example after the API restarted) it is replaced.
    """
    for _ in range(WRITE_ATTEMPTS):
        doc = AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id, **VISIBLE}
        ).run()
        if doc is None:
            return "gone"
        if doc.turn is not None and doc.turn.request_id == request_id:
            return "same_turn"
        if doc.turn is not None and doc.turn.status == "running" and not replace_running:
            return "busy"
        if len(doc.messages) < start_index:
            return "conflict"
        prefix = doc.messages[:start_index]
        if transcript_digest([*prefix, *([user_message] if user_message else [])]) != digest:
            return "conflict"
        if doc.turn is not None and doc.turn.status == "running":
            # The turn replaced runs nowhere: what it saved stays, marked interrupted, not
            # as an answer still in progress.
            prefix = _interrupted(prefix, doc.turn.request_id)
        timestamp = now()
        turn = AgentChatServerTurn(
            request_id=request_id,
            project_id=project_id,
            start_index=start_index,
            continuing=user_message is None,
            started_at=timestamp,
            updated_at=timestamp,
        )
        changes: dict[str, Any] = {
            "messages": [
                m.model_dump() for m in [*prefix, *([user_message] if user_message else [])]
            ],
            "turn": turn.model_dump(),
            "updated_at": timestamp,
        }
        if user_message is not None and doc.title == "New Chat" and user_message.content:
            changes["title"] = user_message.content[:50]
        result = sessions_collection().update_one(
            {"_id": doc.id, **VISIBLE, **at_revision(doc.revision)},
            {"$set": changes, "$inc": {"revision": 1}},
        )
        if result.matched_count:
            return "claimed"
    return "conflict"


@dataclass(frozen=True)
class RecordedTurn:
    """The recorded turn of a chat and its messages, as stored."""

    turn: AgentChatServerTurn
    messages: list[AgentChatMessage]


def recorded_turn(username: str, session_id: str, request_id: str) -> RecordedTurn | None:
    """Turn ``request_id`` when it is the chat's recorded turn, with its messages."""
    doc = AgentChatSessionDocument.find_one(
        {"username": username, "session_id": session_id, **VISIBLE}
    ).run()
    if doc is None or doc.turn is None or doc.turn.request_id != request_id:
        return None
    bounds = run_bounds(doc.messages, request_id)
    return RecordedTurn(
        turn=doc.turn, messages=doc.messages[bounds[0] : bounds[1]] if bounds else []
    )


@dataclass(frozen=True)
class TurnWrite:
    """What writing a turn's messages did.

    ``saved``: written. ``ended``: the turn had already ended; ``messages`` are
    its stored ones. ``gone``: the chat was deleted or records another turn now.
    """

    outcome: Literal["saved", "ended", "gone"]
    messages: list[AgentChatMessage]


def write_turn(
    username: str,
    session_id: str,
    request_id: str,
    run: list[AgentChatMessage],
    *,
    status: TurnStatus = "running",
    error: str | None = None,
) -> TurnWrite:
    """Store ``run`` as the messages of the running turn ``request_id``.

    With a ``status`` other than ``running`` the turn ends: an ended turn is
    never written again, so a write that arrives late (a second stream of the
    same turn, a progress write) cannot replace its end. Raises the database's
    errors, so the caller can try again.
    """
    for _ in range(WRITE_ATTEMPTS):
        doc = AgentChatSessionDocument.find_one(
            {"username": username, "session_id": session_id, **VISIBLE}
        ).run()
        if doc is None or doc.turn is None or doc.turn.request_id != request_id:
            return TurnWrite("gone", [])
        bounds = run_bounds(doc.messages, request_id)
        if doc.turn.status != "running":
            return TurnWrite("ended", doc.messages[bounds[0] : bounds[1]] if bounds else [])
        start = bounds[0] if bounds else min(doc.turn.start_index, len(doc.messages))
        timestamp = now()
        changes: dict[str, Any] = {
            "messages": [m.model_dump() for m in [*doc.messages[:start], *run]],
            "turn.start_index": start,
            "turn.updated_at": timestamp,
            "updated_at": timestamp,
        }
        if status != "running":
            changes.update({"turn.status": status, "turn.ended_at": timestamp, "turn.error": error})
        result = sessions_collection().update_one(
            {
                "_id": doc.id,
                **VISIBLE,
                **at_revision(doc.revision),
                "turn.request_id": request_id,
                "turn.status": "running",
            },
            {"$set": changes, "$inc": {"revision": 1}},
        )
        if result.matched_count:
            return TurnWrite("saved", run)
    raise RuntimeError(f"Could not write turn {request_id}: the chat kept changing")


def request_turn_stop(username: str, session_id: str, turn_request_id: str | None) -> None:
    """Note that the user stopped the running recorded turn, so it ends as stopped."""
    query: dict[str, Any] = {
        "username": username,
        "session_id": session_id,
        **VISIBLE,
        "turn.status": "running",
    }
    if turn_request_id is not None:
        query["turn.request_id"] = turn_request_id
    sessions_collection().update_one(query, {"$set": {"turn.stop_requested": True}})


def turn_stop_requested(username: str, session_id: str, request_id: str) -> bool:
    """Whether the user stopped turn ``request_id``, from any window or API process."""
    recorded = recorded_turn(username, session_id, request_id)
    return recorded is not None and recorded.turn.stop_requested
