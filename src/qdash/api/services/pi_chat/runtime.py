"""Session state and turn control in the Pi Agent Runtime.

Stops, reads, and steers the turn running for a chat, forks a chat into a branch,
and removes runtime stores no QDash session uses any more.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, cast

import httpx
from pydantic import ValidationError

from qdash.agent.contracts.models import ChatTurnStart
from qdash.api.services.agent_chat import (
    BranchRefusedError,
    ForkedBranch,
    ForkSettledError,
    RuntimeTarget,
    StopOutcome,
    store_generation,
    store_in_use,
)
from qdash.api.services.agent_chat import (
    runtime_target as _stored_runtime_target,
)
from qdash.api.services.pi_chat.config import FORK_TIMEOUT, RUNTIME_URL, runtime_headers
from qdash.api.services.pi_chat.payload import target_payload, turn_start_payload
from qdash.dbmodel.agent_chat_session import AgentChatSessionDocument

if TYPE_CHECKING:
    from qdash.api.services.chat_types import (
        ActiveRuntimeTurnDict,
        ChatTurnStartDict,
        SteerRequestPayload,
        SteerResultDict,
        SteerStatus,
        UnavailableRuntimeTurnDict,
    )
    from qdash.api.services.pi_chat.config import QDashAuth

logger = logging.getLogger(__name__)


def _find_session(username: str, session_id: str) -> AgentChatSessionDocument | None:
    """Find one persisted session from synchronous Bunnet code."""
    query = AgentChatSessionDocument.find_one(
        AgentChatSessionDocument.username == username,
        AgentChatSessionDocument.session_id == session_id,
    )
    return cast("AgentChatSessionDocument | None", query.run())


def _ensure_agent_session(username: str, session_id: str) -> None:
    """Create a minimal analysis session when only a browser-cached session exists."""
    if _find_session(username, session_id) is not None:
        return
    if store_in_use(username, session_id):
        # A deleted chat whose branches still use its store; it is not recreated.
        return
    from pymongo.errors import DuplicateKeyError

    try:
        AgentChatSessionDocument(
            username=username,
            session_id=session_id,
            title="Analysis",
        ).insert()
    except DuplicateKeyError:
        # Another request restored the same cached session first.
        return


async def ensure_agent_session(username: str, session_id: str) -> None:
    """Ensure analysis state has a durable destination without blocking the event loop."""
    await asyncio.to_thread(_ensure_agent_session, username, session_id)


async def runtime_target(username: str, session_id: str) -> RuntimeTarget:
    """Where the runtime keeps the user's chat, resolved from its stored session only.

    Raises ``ChatUnavailableError`` for a branch still being created, or a
    deleted chat whose store its branches still use.
    """
    return await _stored_runtime_target(username, session_id)


async def abort_runtime_turn(
    username: str,
    session_id: str,
    target: RuntimeTarget | None = None,
    *,
    stored_with: QDashAuth | None = None,
    turn_request_id: str | None = None,
) -> StopOutcome:
    """Stop the turn the runtime is running for this session, if any.

    Closing the SSE stream alone does not cancel durable work in the runtime,
    so the chat's Stop button calls this. It stops only this chat's turn, never
    one of another branch of the same store. ``stopped``: the runtime stopped
    the turn, or will as soon as its message is admitted. ``not_running``: the
    runtime runs no turn of this chat. ``unknown``: the runtime could not be
    reached or did not answer as expected, so the turn may still run.

    With ``stored_with`` (the user's credentials), for a deleted chat: when no
    turn of it runs, the work the runtime's store kept for it from before a
    restart is stopped too, while the runtime holds the store, without running
    any of it. ``stopped`` then also means that work will run no model or tool
    again; ``not_running``, that there was none.

    With ``turn_request_id``, only the turn that request started is stopped; a
    newer turn of the chat is ``not_running`` for this stop.
    """
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(
                f"{RUNTIME_URL}/chat/abort",
                headers={
                    **runtime_headers(),
                    **(stored_with.headers() if stored_with is not None else {}),
                },
                json={
                    "owner_id": username,
                    "conversation_id": session_id,
                    **target_payload(session_id, target),
                    **({"include_stored": True} if stored_with is not None else {}),
                    **({"turn_request_id": turn_request_id} if turn_request_id is not None else {}),
                },
            )
    except (httpx.HTTPError, RuntimeError):
        logger.warning("Could not abort Pi turn for session %s", session_id, exc_info=True)
        return "unknown"
    if response.status_code == httpx.codes.OK:
        return "stopped"
    if response.status_code == httpx.codes.NOT_FOUND:
        return "not_running"
    logger.warning(
        "Pi runtime answered HTTP %s to stopping session %s", response.status_code, session_id
    )
    return "unknown"


# ``active_runtime_turn`` when the runtime could not say whether a turn runs.
RUNTIME_TURN_UNKNOWN: UnavailableRuntimeTurnDict = {"running": False, "unavailable": True}


async def active_runtime_turn(
    username: str,
    session_id: str,
    *,
    auth: QDashAuth,
    target: RuntimeTarget | None = None,
) -> ActiveRuntimeTurnDict:
    """Which turn runs this chat now, read from the runtime's memory.

    Read-only: it opens no store and starts nothing. The runtime names the turn
    only for the user's own chat (``owner_id`` is the signed-in user) in the
    project the turn was sent from. ``running`` false is the runtime's own answer
    that no turn of the chat runs. When the runtime cannot be reached or answers
    unexpectedly, the reply is ``unavailable`` (with ``running`` false): a turn may
    still run, so no caller may take it for ended; the chat asks again later.
    """
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(
                f"{RUNTIME_URL}/chat/active",
                headers={**runtime_headers(), **auth.headers()},
                json={
                    "owner_id": username,
                    "conversation_id": session_id,
                    **target_payload(session_id, target),
                },
            )
        body = response.json() if response.status_code == httpx.codes.OK else None
    except (httpx.HTTPError, RuntimeError, ValueError):
        logger.warning("Could not read the running turn of session %s", session_id, exc_info=True)
        return RUNTIME_TURN_UNKNOWN.copy()
    if not isinstance(body, dict) or not isinstance(body.get("running"), bool):
        logger.warning(
            "Pi runtime answered HTTP %s to reading the running turn of session %s",
            response.status_code,
            session_id,
        )
        return RUNTIME_TURN_UNKNOWN.copy()
    if body["running"] is False:
        return {"running": False}
    if body.get("other_project") is True:
        return {"running": True, "other_project": True}
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        logger.warning("Pi runtime named no request for the running turn of %s", session_id)
        return RUNTIME_TURN_UNKNOWN.copy()
    started_at = body.get("started_at")
    turn_start: ChatTurnStartDict | None
    try:
        turn_start = turn_start_payload(ChatTurnStart.model_validate(body.get("turn_start")))
    except ValidationError:
        turn_start = None
    return {
        "running": True,
        "turn_request_id": request_id,
        "continuing": body.get("continuing") is True,
        "turn_start": turn_start,
        "started_at": int(started_at)
        if isinstance(started_at, (int, float)) and not isinstance(started_at, bool)
        else None,
    }


class SteerRefusedError(Exception):
    """The runtime refused a steer for a reason the user cannot fix by resending it."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


_STEER_STATUSES: tuple[SteerStatus, ...] = (
    "queued",
    "applied",
    "withdrawn",
    "rejected",
    "not_found",
)


async def steer_runtime_turn(
    username: str,
    session_id: str,
    *,
    request_id: str,
    turn_request_id: str,
    message: str,
    auth: QDashAuth,
    target: RuntimeTarget | None = None,
) -> SteerResultDict:
    """Send a message to the turn running for this session, read before its next step.

    The runtime submits it to the harness the running turn already has open, so
    the turn keeps its own credentials; ``auth`` only proves the caller and must
    name the same project. Only the turn whose request ID is ``turn_request_id``
    admits it. Returns the steer's status (``queued``, ``applied``,
    ``withdrawn``, or ``rejected`` when that turn is not running and the
    runtime's store has never seen this request ID).
    """
    return await _post_steer(
        "/chat/steer",
        {
            "owner_id": username,
            "conversation_id": session_id,
            "request_id": request_id,
            "turn_request_id": turn_request_id,
            "message": message,
            **target_payload(session_id, target),
        },
        auth,
    )


async def steer_runtime_status(
    username: str,
    session_id: str,
    *,
    request_id: str,
    auth: QDashAuth,
    target: RuntimeTarget | None = None,
) -> SteerResultDict:
    """Where a steer stands, read from the runtime's store without sending it.

    Never admits the steer or starts a run. ``not_found`` means it was never
    admitted, and the runtime will not admit a request with that ID later: only
    the turn it was sent to could, and the lookup fences it there while that
    turn runs.
    """
    return await _post_steer(
        "/chat/steer/status",
        {
            "owner_id": username,
            "conversation_id": session_id,
            "request_id": request_id,
            **target_payload(session_id, target),
        },
        auth,
    )


async def _post_steer(path: str, payload: SteerRequestPayload, auth: QDashAuth) -> SteerResultDict:
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        response = await client.post(
            f"{RUNTIME_URL}{path}",
            headers={**runtime_headers(), **auth.headers()},
            json=payload,
        )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code in (httpx.codes.OK, httpx.codes.CONFLICT) and isinstance(body, dict):
        status = body.get("status")
        if status in _STEER_STATUSES:
            return {
                "status": status,
                "reason": body.get("reason") if isinstance(body.get("reason"), str) else None,
                "entry_id": body.get("entry_id") if isinstance(body.get("entry_id"), str) else None,
            }
    if response.status_code == httpx.codes.FORBIDDEN:
        raise SteerRefusedError(403, "The message belongs to another project")
    detail = body.get("error") if isinstance(body, dict) else None
    raise SteerRefusedError(
        502, str(detail or f"Agent runtime returned HTTP {response.status_code}")
    )


async def fork_runtime_branch(
    username: str,
    store_session_id: str,
    source_conversation_id: str | None,
    entry_id: str,
    target_session_id: str,
    *,
    auth: QDashAuth,
) -> ForkedBranch:
    """Fork the chat's conversation at one answer, in its runtime store.

    Idempotent by ``target_session_id``. Raises ``BranchRefusedError`` when the
    runtime refused the fork (it then created nothing), ``ForkSettledError``
    when the runtime failed it or was never reached, and another
    ``httpx.HTTPError`` when the request may still run there (a timeout).
    """
    generation = await asyncio.to_thread(store_generation, username, store_session_id)
    try:
        async with httpx.AsyncClient(timeout=FORK_TIMEOUT, trust_env=False) as client:
            response = await client.post(
                f"{RUNTIME_URL}/chat/branch",
                headers={**runtime_headers(), **auth.headers()},
                json={
                    "owner_id": username,
                    "store_session_id": store_session_id,
                    "store_generation": generation,
                    **(
                        {"source_conversation_id": source_conversation_id}
                        if source_conversation_id is not None
                        else {}
                    ),
                    "entry_id": entry_id,
                    "target_session_id": target_session_id,
                },
            )
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise ForkSettledError("The agent runtime was not reached") from exc
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code == httpx.codes.OK and isinstance(body, dict):
        conversation_id = body.get("conversation_id")
        if isinstance(conversation_id, str) and conversation_id:
            return ForkedBranch(conversation_id, body.get("created") is True)
    if response.status_code in (400, 404, 409):
        detail = body.get("error") if isinstance(body, dict) else None
        reason = body.get("reason") if isinstance(body, dict) else None
        raise BranchRefusedError(
            response.status_code,
            str(detail or "The answer cannot be branched from"),
            reason if isinstance(reason, str) else None,
        )
    msg = f"Agent runtime returned HTTP {response.status_code}"
    raise ForkSettledError(msg)


async def delete_runtime_session_state(
    username: str, session_id: str, generation: str | None = None
) -> bool:
    """Remove a Pi store and workspace no QDash session uses any more; True once removed.

    ``session_id`` names the store: the chat's own ID, or for branches the
    store they share, removed with the last session that uses it. With
    ``generation``, only that incarnation of the store is removed: True also
    when it is gone already and the store is a newer one, which stays. The
    runtime refuses while a turn, a fork, or another removal holds the store;
    that and any other failure is logged and answers False.
    """
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.request(
                "DELETE",
                f"{RUNTIME_URL}/session",
                headers=runtime_headers(),
                json={
                    "owner_id": username,
                    "conversation_id": session_id,
                    **({"store_generation": generation} if generation is not None else {}),
                },
            )
            response.raise_for_status()
    except (httpx.HTTPError, RuntimeError):
        logger.warning(
            "Could not delete Pi durable state for session %s owned by %s",
            session_id,
            username,
            exc_info=True,
        )
        return False
    return True


async def remove_runtime_store(
    username: str,
    store_session_id: str,
    generation: str,
    deleted_chats: list[tuple[str, RuntimeTarget]],
    *,
    attempts: int = 3,
    retry_delay: float = 0.5,
) -> bool:
    """Remove ``generation`` of a store after its last session was deleted; True once
    the runtime confirmed it is gone.

    When the runtime refuses because a turn still holds the store, the turns
    of ``deleted_chats`` (the deleted chats of that store, each by its exact
    target) are stopped and the removal is tried again, up to ``attempts``
    times. A chat that is not deleted is never stopped. Every call names the
    generation, so one that arrives late removes nothing newer.
    """
    for attempt in range(attempts):
        if await delete_runtime_session_state(username, store_session_id, generation):
            return True
        for session_id, target in deleted_chats:
            await abort_runtime_turn(username, session_id, target)
        if attempt + 1 < attempts:
            await asyncio.sleep(retry_delay * (attempt + 1))
    return False
