"""The API's background loop that finishes intervention and session side effects."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_intervention.forum import AgentInterventionForumService
from qdash.api.services.agent.agent_intervention.service import AgentInterventionService
from qdash.api.services.calibration_session.agent_gate import (
    OPEN_STATUS_VALUES,
    expire_session_if_due,
)
from qdash.common.utils.datetime import now
from qdash.repository.agent_session import MongoAgentSessionRepository

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60.0
# How long a cancelled loop waits for the step it is running before it gives up on it.
SHUTDOWN_WAIT_SECONDS = 10.0
# Overdue sessions expired in one pass; the rest wait for the next pass.
EXPIRE_BATCH_SIZE = 20


def expire_overdue_sessions(
    sessions: MongoAgentSessionRepository | None = None, *, limit: int = EXPIRE_BATCH_SIZE
) -> int:
    """Expire open sessions whose expiry passed, so their end is announced without a reader.

    Returns how many sessions this call expired; a session another worker expired first is
    not counted, and announces its end only once.
    """
    repository = sessions or MongoAgentSessionRepository()
    overdue = repository.list_overdue(statuses=OPEN_STATUS_VALUES, at=now(), limit=limit)
    return sum(1 for doc in overdue if expire_session_if_due(doc))


def run_intervention_sweeper(
    service: AgentInterventionService | None = None,
    *,
    interval_seconds: float = SWEEP_INTERVAL_SECONDS,
    stop: threading.Event | None = None,
) -> asyncio.Task[None]:
    """Start the loop that finishes the side effects of interventions and sessions.

    Every pass writes the records of pauses whose request crashed, opens due intervention
    Forum threads, and expires overdue sessions, which emits their ``agent.session`` end
    event. Each API worker runs its own loop; the leases and the status-guarded updates keep
    two workers from opening the same thread or ending the same session twice.

    Setting ``stop`` ends the loop before its next step. Cancelling the task sets it and
    waits up to ``SHUTDOWN_WAIT_SECONDS`` for the step in progress, whose thread would
    otherwise keep using the database, so await the cancelled task before closing it.
    """
    sweeper_service = service or AgentInterventionService()
    forum_threads = AgentInterventionForumService()
    stop_event = stop if stop is not None else threading.Event()

    # Each step has its own error boundary, so one failure does not skip the rest.
    steps: tuple[tuple[Callable[[], object], str], ...] = (
        # Runs first: it writes the records of crashed pauses, so their threads are opened in
        # the same pass.
        (sweeper_service.materialize_pending_pauses, "Agent intervention pending pause recovery"),
        (forum_threads.sweep, "Agent intervention Forum thread sweep"),
        (expire_overdue_sessions, "Agent session expiry sweep"),
    )

    async def run_step(step: Callable[[], object], label: str) -> None:
        running = asyncio.ensure_future(asyncio.to_thread(step))
        try:
            await asyncio.shield(running)
        except asyncio.CancelledError:
            stop_event.set()
            await asyncio.wait({running}, timeout=SHUTDOWN_WAIT_SECONDS)
            if running.done() and not running.cancelled() and running.exception():
                logger.warning("%s failed while stopping", label)
            raise
        except Exception:
            logger.exception("%s failed", label)

    async def sweep() -> None:
        while not stop_event.is_set():
            await asyncio.sleep(interval_seconds)
            for step, label in steps:
                if stop_event.is_set():
                    return
                await run_step(step, label)

    return asyncio.get_running_loop().create_task(sweep())
