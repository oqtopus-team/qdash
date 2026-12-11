"""The API's background loop that finishes intervention and session side effects."""

from __future__ import annotations

import asyncio
import logging

from qdash.api.services.agent_intervention.forum import AgentInterventionForumService
from qdash.api.services.agent_intervention.service import AgentInterventionService
from qdash.api.services.agent_session_gate import OPEN_STATUS_VALUES, expire_session_if_due
from qdash.common.utils.datetime import now
from qdash.repository.agent_session import MongoAgentSessionRepository

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60.0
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
) -> asyncio.Task[None]:
    """Start the loop that finishes the side effects of interventions and sessions.

    Every pass writes the records of pauses whose request crashed, opens due intervention
    Forum threads, and expires overdue sessions, which emits their ``agent.session`` end
    event. Each API worker runs its own loop; the leases and the status-guarded updates keep
    two workers from opening the same thread or ending the same session twice.
    """
    sweeper_service = service or AgentInterventionService()
    forum_threads = AgentInterventionForumService()

    async def sweep() -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            # Each step has its own error boundary, so one failure does not skip the rest.
            try:
                # Runs first: it writes the records of crashed pauses, so their threads are
                # opened in the same pass.
                await asyncio.to_thread(sweeper_service.materialize_pending_pauses)
            except Exception:
                logger.exception("Agent intervention pending pause recovery failed")
            try:
                await asyncio.to_thread(forum_threads.sweep)
            except Exception:
                logger.exception("Agent intervention Forum thread sweep failed")
            try:
                await asyncio.to_thread(expire_overdue_sessions)
            except Exception:
                logger.exception("Agent session expiry sweep failed")

    return asyncio.get_running_loop().create_task(sweep())
