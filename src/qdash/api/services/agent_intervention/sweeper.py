"""The API's background loop that finishes intervention and session side effects."""

from __future__ import annotations

import asyncio
import logging

from qdash.api.services.agent_intervention.forum import AgentInterventionForumService
from qdash.api.services.agent_intervention.service import AgentInterventionService

logger = logging.getLogger(__name__)

NOTIFICATION_SWEEP_INTERVAL_SECONDS = 60.0


def run_notification_sweeper(
    service: AgentInterventionService | None = None,
    *,
    interval_seconds: float = NOTIFICATION_SWEEP_INTERVAL_SECONDS,
) -> asyncio.Task[None]:
    """Start the loop that finishes the side effects of interventions and sessions.

    Every pass opens due intervention Forum threads, whether or not Slack is configured.
    When Slack agent notifications are on, it also retries due Slack deliveries, sends due
    session start and end messages, and expires overdue sessions. Each API worker runs its
    own loop; the leases keep two workers from posting or opening the same thing at once.
    """
    # Imported here: the session lifecycle messages reuse this package's delivery rules.
    from qdash.api.services.agent_session_notifications import AgentSessionNotificationService

    sweeper_service = service or AgentInterventionService()
    slack_enabled = sweeper_service.notifier.is_enabled()
    lifecycle = AgentSessionNotificationService(sweeper_service.notifier)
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
            if not slack_enabled:
                continue
            try:
                await asyncio.to_thread(sweeper_service.retry_due_notifications)
            except Exception:
                logger.exception("Agent intervention Slack sweep failed")
            try:
                # Expires overdue sessions too, so their end is announced without a reader.
                await asyncio.to_thread(lifecycle.sweep)
            except Exception:
                logger.exception("Agent session lifecycle Slack sweep failed")

    return asyncio.get_running_loop().create_task(sweep())
