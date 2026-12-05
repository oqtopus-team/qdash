"""New intervention records and the session update that pauses on one."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict
from uuid import uuid4

from qdash.api.services.agent_intervention.plan import plan_hash
from qdash.api.services.agent_session_gate import raw_document
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentInterventionEvent,
    AgentInterventionForumThread,
    AgentInterventionReason,
    AgentNotificationDelivery,
    AgentNotificationStatus,
    AgentSessionStatus,
)
from qdash.dbmodel.agent_session import AgentInterventionDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import CreateAgentInterventionRequest
    from qdash.datamodel.agent_session import AgentModelIdentity
    from qdash.dbmodel.agent_session import AgentActionDocument, AgentSessionDocument


class PendingIntervention(TypedDict):
    """``AgentSessionDocument.pending_intervention``: the records a pause still writes."""

    intervention: dict[str, Any]
    action: dict[str, Any] | None


class PauseUpdate(TypedDict):
    """The session fields that pause it on one intervention."""

    status: str
    active_intervention_id: str
    pending_intervention: PendingIntervention


def pause_update(
    doc: AgentInterventionDocument, *, action: AgentActionDocument | None = None
) -> PauseUpdate:
    """The session fields that pause it on ``doc`` and carry the records to write."""
    return {
        "status": AgentSessionStatus.WAITING_FOR_HUMAN.value,
        "active_intervention_id": doc.intervention_id,
        "pending_intervention": {
            "intervention": raw_document(doc),
            "action": raw_document(action) if action is not None else None,
        },
    }


def initial_forum_thread() -> AgentInterventionForumThread:
    """The Forum thread state stored with a new intervention: due now, Slack or not."""
    return AgentInterventionForumThread(next_attempt_at=now())


def initial_delivery(*, notify: bool) -> AgentNotificationDelivery:
    """The Slack delivery state stored with a new intervention: due now when Slack is on."""
    if notify:
        return AgentNotificationDelivery(
            status=AgentNotificationStatus.PENDING, next_attempt_at=now()
        )
    return AgentNotificationDelivery(status=AgentNotificationStatus.DISABLED)


def new_intervention_document(
    *,
    session: AgentSessionDocument,
    username: str,
    body: CreateAgentInterventionRequest,
    request_hash: str,
    pauses: bool,
    notify: bool,
) -> AgentInterventionDocument:
    """A requested intervention, not yet persisted; ``pauses`` when its session is active."""
    timestamp = now()
    return AgentInterventionDocument(
        intervention_id=str(uuid4()),
        project_id=session.project_id,
        session_id=session.session_id,
        chip_id=session.chip_id,
        idempotency_key=body.idempotency_key,
        request_hash=request_hash,
        created_by=username,
        reason=body.reason,
        summary=body.summary,
        question=body.question,
        node_id=body.node_id,
        task_name=body.task_name,
        qids=list(dict.fromkeys(body.qids)),
        attempts=body.attempts,
        previous_intervention_id=body.previous_intervention_id,
        checkpoint=body.checkpoint,
        plan_hash=plan_hash(body.checkpoint) if body.checkpoint else "",
        pauses_session=pauses,
        model=body.model,
        session_status_at_open=session.status,
        session_state_version_at_open=session.state_version,
        notification=initial_delivery(notify=notify),
        forum_thread=initial_forum_thread(),
        events=[
            AgentInterventionEvent(
                at=timestamp,
                actor=username,
                kind="created",
                detail=(
                    "The session was paused"
                    if pauses
                    else f"Recorded on a {session.status.value} session; it cannot resume"
                ),
            )
        ],
        created_at=timestamp,
        updated_at=timestamp,
    )


def request_human_document(
    *,
    session: AgentSessionDocument,
    action_id: str,
    username: str,
    diagnosis: str,
    model: AgentModelIdentity | None,
    notify: bool,
) -> AgentInterventionDocument:
    """The intervention of an authorized ``request_human`` action, not yet persisted.

    ``AgentSessionService.submit_action`` stores it in the same session update that
    pauses the session (see ``pause_update``).
    """
    timestamp = now()
    text = diagnosis.strip() or "The agent asked for a person without a diagnosis."
    return AgentInterventionDocument(
        intervention_id=str(uuid4()),
        project_id=session.project_id,
        session_id=session.session_id,
        chip_id=session.chip_id,
        idempotency_key=f"request-human:{action_id}",
        request_hash="",
        created_by=username,
        reason=AgentInterventionReason.AGENT_REQUEST,
        summary=text[:2000],
        question=text[:2000],
        action_id=action_id,
        pauses_session=True,
        model=model,
        session_status_at_open=session.status,
        session_state_version_at_open=session.state_version,
        notification=initial_delivery(notify=notify),
        forum_thread=initial_forum_thread(),
        events=[
            AgentInterventionEvent(
                at=timestamp,
                actor=username,
                kind="created",
                detail="Requested with a request_human action",
            )
        ],
        created_at=timestamp,
        updated_at=timestamp,
    )
