"""Slack delivery of an intervention's root message and thread replies.

Delivery is recorded on the intervention after it is persisted and never affects the pause:
an attempt takes a lease so two API workers do not post at once, a failure is retried with a
capped backoff up to ``MAX_AUTOMATIC_DELIVERY_ATTEMPTS``, and only an explicit retry goes
beyond that. The session lifecycle messages and the Forum threads share the lease and the
backoff.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from pymongo import ReturnDocument

from qdash.api.services.agent_intervention.records import (
    intervention_collection,
    reload_intervention,
)
from qdash.api.services.agent_session_gate import given
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import AgentNotificationStatus
from qdash.dbmodel.agent_session import AgentInterventionDocument
from qdash.dbmodel.project import ProjectDocument

if TYPE_CHECKING:
    from qdash.api.services.agent_intervention.slack import AgentInterventionSlackNotifier

logger = logging.getLogger(__name__)

# How long one Slack attempt may hold the delivery before another attempt may start.
DELIVERY_LEASE = timedelta(seconds=120)
# Automatic Slack attempts before the delivery is marked failed and needs an explicit retry.
MAX_AUTOMATIC_DELIVERY_ATTEMPTS = 6


def delivery_backoff(attempts: int) -> timedelta:
    """The wait before the next automatic attempt, doubling from 30 s up to 30 min."""
    return timedelta(seconds=min(30 * 2 ** max(attempts - 1, 0), 1800))


_SAFE_ERROR_CODE = re.compile(r"[a-z0-9_.]{1,64}")


def short_error(exc: BaseException) -> str:
    """A delivery error as its type and, for a Slack API error, Slack's error code.

    The exception text is never kept: a transport or client error may quote request
    headers, URLs, or tokens, and this summary is stored, returned by the API, and shown
    in the UI. Slack's ``error`` field is a fixed code such as ``channel_not_found``.
    """
    code: object = None
    response = getattr(exc, "response", None)
    try:
        code = response.get("error") if response is not None else None
    except Exception:
        code = None
    name = type(exc).__name__
    if isinstance(code, str) and _SAFE_ERROR_CODE.fullmatch(code):
        return f"{name}: {code}"
    return name


class InterventionSlackDelivery:
    """Deliver interventions to the agent channel and record every attempt on them."""

    def __init__(self, notifier: AgentInterventionSlackNotifier) -> None:
        """Post through ``notifier``; its settings decide whether delivery is enabled."""
        self._notifier = notifier

    def deliver(self, intervention_id: str, *, explicit: bool = False) -> None:
        """Send the Slack root message once, recording every attempt. Never raises.

        An attempt first takes a lease, so two API workers do not post at the same time. A
        sent message is never posted again. A request that times out after Slack accepted it
        cannot be told apart from a lost one, so a later retry may post a second message.
        """
        try:
            self._deliver(intervention_id, explicit=explicit)
        except Exception:
            logger.exception(
                "Agent intervention %s: Slack delivery bookkeeping failed", intervention_id
            )

    def _deliver(self, intervention_id: str, *, explicit: bool) -> None:
        timestamp = now()
        if not self._notifier.is_enabled():
            intervention_collection().update_one(
                {
                    "intervention_id": intervention_id,
                    "notification.status": {"$in": ["pending", "failed"]},
                },
                {"$set": {"notification.status": AgentNotificationStatus.DISABLED.value}},
            )
            return
        due: list[dict[str, Any]] = [
            {"notification.status": "sending", "notification.lease_until": {"$lt": timestamp}},
        ]
        if explicit:
            due.append({"notification.status": {"$in": ["pending", "failed", "disabled"]}})
        else:
            due.append(
                {
                    "notification.status": "pending",
                    "$or": [
                        {"notification.next_attempt_at": None},
                        {"notification.next_attempt_at": {"$lte": timestamp}},
                    ],
                }
            )
        leased = intervention_collection().find_one_and_update(
            {"intervention_id": intervention_id, "$or": due},
            {
                "$set": {
                    "notification.status": AgentNotificationStatus.SENDING.value,
                    "notification.lease_until": timestamp + DELIVERY_LEASE,
                    "notification.last_attempt_at": timestamp,
                },
                "$inc": {"notification.attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if leased is None:
            return
        doc = reload_intervention(intervention_id)
        if given(doc.notification.message_ts):
            intervention_collection().update_one(
                {"intervention_id": intervention_id},
                {
                    "$set": {
                        "notification.status": AgentNotificationStatus.SENT.value,
                        "notification.lease_until": None,
                    }
                },
            )
            return
        project = ProjectDocument.find_by_id(doc.project_id)
        project_name = project.name if project is not None else doc.project_id
        try:
            channel_id, message_ts = self._notifier.post_root(doc, project_name=project_name)
        except Exception as exc:
            attempts = doc.notification.attempts
            exhausted = explicit or attempts >= MAX_AUTOMATIC_DELIVERY_ATTEMPTS
            intervention_collection().update_one(
                {"intervention_id": intervention_id},
                {
                    "$set": {
                        "notification.status": (
                            AgentNotificationStatus.FAILED.value
                            if exhausted
                            else AgentNotificationStatus.PENDING.value
                        ),
                        "notification.last_error": short_error(exc),
                        "notification.lease_until": None,
                        "notification.next_attempt_at": (
                            None if exhausted else now() + delivery_backoff(attempts)
                        ),
                    }
                },
            )
            logger.warning(
                "Agent intervention %s: Slack delivery attempt %d failed: %s",
                intervention_id,
                attempts,
                short_error(exc),
            )
            return
        intervention_collection().update_one(
            {"intervention_id": intervention_id},
            {
                "$set": {
                    "notification.status": AgentNotificationStatus.SENT.value,
                    "notification.channel_id": channel_id,
                    "notification.message_ts": message_ts,
                    "notification.sent_at": now(),
                    "notification.last_error": "",
                    "notification.lease_until": None,
                    "notification.next_attempt_at": None,
                }
            },
        )

    def retry_due(self, *, limit: int = 20) -> int:
        """Attempt every delivery that is due; returns how many were attempted."""
        if not self._notifier.is_enabled():
            return 0
        timestamp = now()
        docs = cast(
            "list[AgentInterventionDocument]",
            AgentInterventionDocument.find(
                {
                    "$or": [
                        {
                            "notification.status": "pending",
                            "$or": [
                                {"notification.next_attempt_at": None},
                                {"notification.next_attempt_at": {"$lte": timestamp}},
                            ],
                        },
                        {
                            "notification.status": "sending",
                            "notification.lease_until": {"$lt": timestamp},
                        },
                    ]
                },
                limit=limit,
            ).run(),
        )
        for doc in docs:
            self.deliver(doc.intervention_id)
        return len(docs)

    def post_update(self, intervention_id: str, text: str) -> None:
        """Reply in the Slack thread with a status update; failures are recorded. Never raises."""
        try:
            if not self._notifier.is_enabled():
                return
            doc = reload_intervention(intervention_id)
            if doc.notification.status != AgentNotificationStatus.SENT:
                # The root message, when it is sent, shows the current status.
                return
            try:
                self._notifier.post_reply(doc, text)
                error = ""
            except Exception as exc:
                error = short_error(exc)
                logger.warning(
                    "Agent intervention %s: Slack reply failed: %s", intervention_id, error
                )
            intervention_collection().update_one(
                {"intervention_id": intervention_id},
                {"$set": {"notification.last_reply_error": error}},
            )
        except Exception:
            logger.exception(
                "Agent intervention %s: Slack reply bookkeeping failed", intervention_id
            )
