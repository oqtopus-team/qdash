"""Merge a client's save of a chat with the turns the server records.

The API records a chat turn's messages itself as the runtime streams them, so
the saved chat holds the turn's progress and its end whether or not a browser
watches it. ``turn`` names the latest such turn; the messages of every recorded
turn carry its request ID (``turn_request_id``), and the latest turn's sit
together from ``turn.start_index``. A client save keeps all of them, in the
stored order (``merge_saved_messages``). Every write of ``messages`` is
conditional on ``revision`` and bumps it, so a write based on an older copy is
merged again rather than replacing a newer one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from qdash.api.services.agent.chat.transcript import to_json

if TYPE_CHECKING:
    from qdash.repository.agent_chat_session import AgentChatMessage, AgentChatSessionRecord


def _feedback_of(content: str) -> tuple[bool, Any, dict[str, Any] | None]:
    """(has feedback, the feedback, the payload without it) of a blocks message."""
    try:
        payload = json.loads(content)
    except ValueError:
        return False, None, None
    if not isinstance(payload, dict) or not isinstance(payload.get("blocks"), list):
        return False, None, None
    has = "feedback" in payload
    feedback = payload.pop("feedback", None)
    return has, feedback, payload


def _with_feedback(server: AgentChatMessage, state: tuple[bool, Any]) -> AgentChatMessage:
    """The server's answer with the rating ``state`` (has a rating, the rating).

    Only the ``feedback`` key changes: the answer itself (its blocks, trace,
    entry ID, and timestamps) stays the server's.
    """
    had, previous, payload = _feedback_of(server.content)
    if payload is None or state == (had, previous):
        return server
    if state[0]:
        payload["feedback"] = state[1]
    return server.model_copy(update={"content": to_json(payload)})


_Key = tuple[str, str]


@dataclass(frozen=True)
class _Keyed:
    """A message of a recorded turn's run, with what identifies it within the turn.

    ``intrinsic``: the turn's own user message, a steer (its request ID), or an
    answer with a runtime entry. ``positional``, for an answer: the message that
    follows it in the run (a steer, the turn's user message) or ``last``; None
    when an answer follows it.
    """

    at: int
    message: AgentChatMessage
    intrinsic: _Key | None
    positional: _Key | None


def _keyed_run(run: list[tuple[int, AgentChatMessage]]) -> list[_Keyed]:
    """Key each message of one turn's run (as one copy orders it)."""
    keyed: list[_Keyed] = []
    for i, (at, m) in enumerate(run):
        rid = m.turn_request_id or ""
        if m.role == "user":
            intrinsic: _Key | None = ("steer", m.steer.request_id) if m.steer else ("user", rid)
            keyed.append(_Keyed(at, m, intrinsic, None))
            continue
        nxt = run[i + 1][1] if i + 1 < len(run) else None
        positional: _Key | None
        if nxt is None:
            positional = ("last", rid)
        elif nxt.role == "user":
            positional = (
                ("before-steer", nxt.steer.request_id) if nxt.steer else ("before-user", rid)
            )
        else:
            positional = None
        entry = ("entry", m.entry_id) if m.entry_id is not None and m.entry_id != "" else None
        keyed.append(_Keyed(at, m, entry, positional))
    return keyed


def _has_entry(m: AgentChatMessage) -> bool:
    return m.entry_id is not None and m.entry_id != ""


def _stored_copy(run: list[_Keyed], client: _Keyed) -> _Keyed | None:
    """The stored message of a recorded turn's ``run`` that ``client`` is a copy of.

    Known by, in order: the turn's user message or a steer by what it is; an
    answer by its runtime entry, else by being equal to one stored answer
    (without the rating), else by its place in the turn (before a steer, before
    the turn's message, or last), never by its index, which differs between
    folds. Two answers with different entries are never the same. None when no
    stored message, or more than one, fits.
    """
    m = client.message
    same_role = [s for s in run if s.message.role == m.role]
    if m.role == "user":
        found = [s for s in same_role if s.intrinsic == client.intrinsic]
    elif _has_entry(m) and any(s.message.entry_id == m.entry_id for s in same_role):
        found = [s for s in same_role if s.message.entry_id == m.entry_id]
    else:
        unlike = [s for s in same_role if not (_has_entry(s.message) and _has_entry(m))]
        found = [s for s in unlike if _comparable(s.message) == _comparable(m)]
        if len(found) != 1:
            found = [
                s for s in unlike if s.positional is not None and s.positional == client.positional
            ]
    return found[0] if len(found) == 1 else None


def _comparable(m: AgentChatMessage) -> tuple[Any, ...]:
    """A client-owned message without its rating, to find it in another copy.

    A plain-text answer and the blocks form the page wraps it in to rate it
    compare equal.
    """
    content: str = m.content
    _, _, payload = _feedback_of(m.content)
    if payload is not None:
        blocks = payload["blocks"]
        block = blocks[0] if len(blocks) == 1 else None
        if (
            set(payload) <= {"blocks", "assessment"}
            and payload.get("assessment") is None
            and isinstance(block, dict)
            and set(block) <= {"type", "content", "chart"}
            and block.get("type") == "text"
            and block.get("chart") is None
            and isinstance(text := block.get("content"), str)
        ):
            content = text
        else:
            content = to_json(payload)
    return (m.role, content, m.steer.request_id if m.steer else None, m.turn_request_id)


def merge_saved_messages(
    doc: AgentChatSessionRecord, incoming: list[AgentChatMessage]
) -> list[AgentChatMessage]:
    """What a client save of ``incoming`` stores, keeping every server-recorded turn.

    A message is durable when it carries the request ID (``turn_request_id``) of
    a turn the chat records; every other message is client-owned. The result
    keeps these invariants, whatever the copy holds:

    1. The durable messages are exactly the stored ones, in stored order, each
       once. A copy that omits, repeats, reorders, or holds part of a recorded
       turn cannot remove, repeat, move, or change one: to change the
       conversation from an earlier point, a new turn is sent from there, which
       truncates the chat when it is claimed (``claim_turn``).
    2. Of a durable message, only an answer's rating (``feedback``) comes from
       the client, from the client's copy of that same answer
       (``_stored_copy``: its runtime entry, an equal stored answer, or its
       place in the turn, never its index). When the client's copies of it
       disagree, or none is known, the stored rating stays. A copy of it without
       a rating clears it: the last save wins, as for every client change.
    3. Client-owned messages keep the copy's order, each at most once, and each
       follows every durable message that preceded it in the copy (a durable
       copy repeated or out of order moves nothing; one not known anchors at
       the end of its turn). Between two durable messages the copy holds next
       to each other in the chat, the client-owned messages are the copy's.
       Where the copy lacks durable messages in between (a copy saved before a
       turn, or one that dropped it), it did not see that part of the chat:
       the stored client-owned messages there that the copy does not hold
       (equal by role, text without rating, steer, and request ID) are kept;
       a copy's message equal to one of them takes its place, and the copy's
       others go before the next such message or at the end of that part.
    4. While the latest recorded turn runs, nothing from its start on comes from
       the client.
    """
    turn = doc.turn
    running = turn.request_id if turn is not None and turn.status == "running" else None
    recorded = {m.turn_request_id for m in doc.messages if m.turn_request_id is not None}
    if running is not None:
        recorded.add(running)
    if not recorded:
        return incoming

    # The stored chat, with a marker (None) where a running turn that has no
    # message yet (a continue just claimed) starts. The marker is durable.
    items: list[AgentChatMessage | None] = list(doc.messages)
    if running is not None and not any(m.turn_request_id == running for m in doc.messages):
        items.insert(min(turn.start_index if turn else 0, len(items)), None)

    def durable(x: AgentChatMessage | None) -> bool:
        return x is None or x.turn_request_id in recorded

    def runs(messages: list[AgentChatMessage | None]) -> dict[str, list[_Keyed]]:
        grouped: dict[str, list[tuple[int, AgentChatMessage]]] = {}
        for at, m in enumerate(messages):
            if m is not None and m.turn_request_id in recorded:
                grouped.setdefault(m.turn_request_id, []).append((at, m))
        return {rid: _keyed_run(run) for rid, run in grouped.items()}

    server_runs = runs(items)
    ends = {rid: run[-1].at for rid, run in server_runs.items()}
    if None in items:
        ends[running or ""] = items.index(None)

    # Where each durable copy is stored, and the client's copies of each stored message.
    stored_at: dict[int, int] = {}
    copies: dict[int, list[AgentChatMessage]] = {}
    for rid, client_run in runs(list(incoming)).items():
        for c in client_run:
            found = _stored_copy(server_runs.get(rid, []), c)
            if found is not None:
                stored_at[c.at] = found.at
                copies.setdefault(found.at, []).append(c.message)
            else:
                # Not known: it stands for somewhere in its turn, so it anchors at its end.
                stored_at[c.at] = ends[rid]

    def emit(at: int) -> AgentChatMessage | None:
        m = items[at]
        if m is None or m.role != "assistant":
            return m
        states: list[tuple[bool, Any]] = []
        for c in copies.get(at, []):
            has, feedback, payload = _feedback_of(c.content)
            if payload is not None and (has, feedback) not in states:
                states.append((has, feedback))
        return _with_feedback(m, states[0]) if len(states) == 1 else m

    # The durable messages the copy holds in stored order, and the client-owned
    # messages that follow each of them (-1: before any).
    anchors = [-1]
    owned: dict[int, list[int]] = {}
    for i, m in enumerate(incoming):
        if m.turn_request_id in recorded:
            if stored_at[i] > anchors[-1]:
                anchors.append(stored_at[i])
        else:
            owned.setdefault(anchors[-1], []).append(i)
    anchors.append(len(items))

    # Which stored client-owned message each client-owned message of the copy is:
    # the first equal one not taken yet.
    unmatched: dict[tuple[Any, ...], list[int]] = {}
    for at, x in enumerate(items):
        if x is not None and not durable(x):
            unmatched.setdefault(_comparable(x), []).append(at)
    in_copy: dict[int, int] = {}
    for i, m in enumerate(incoming):
        if m.turn_request_id not in recorded and (equal := unmatched.get(_comparable(m), [])):
            in_copy[equal.pop(0)] = i

    merged: list[AgentChatMessage | None] = []
    for held, following in pairwise(anchors):
        if held >= 0:
            merged.append(emit(held))
        theirs = owned.get(held, [])
        part = range(held + 1, following)
        if not any(durable(items[at]) for at in part):
            # The copy saw this part of the chat as the server has it: it is the copy's.
            merged.extend(incoming[i] for i in theirs)
            continue
        # The copy lacks durable messages here: keep the stored ones and the stored
        # client-owned messages the copy does not hold, with the copy's in between.
        place = {i: k for k, i in enumerate(theirs)}
        taken = 0
        for at in part:
            x = items[at]
            if durable(x):
                merged.append(emit(at))
            elif at not in in_copy:
                merged.append(x)
            elif in_copy[at] in place:
                upto = place[in_copy[at]] + 1
                merged.extend(incoming[i] for i in theirs[taken:upto])
                taken = max(taken, upto)
        merged.extend(incoming[i] for i in theirs[taken:])

    if running is not None:
        # The running turn and its place are the server's until it ends.
        first = next(i for i, m in enumerate(merged) if m is None or m.turn_request_id == running)
        merged[first:] = [emit(s.at) for s in server_runs.get(running, [])]
    return [m for m in merged if m is not None]
