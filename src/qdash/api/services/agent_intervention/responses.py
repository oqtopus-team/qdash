"""What QDash answers about an intervention: its state, resume blockers, and options."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.schemas.agent_session import (
    AgentInterventionResponse,
    AgentNotificationDeliveryResponse,
    AgentResumeOption,
)
from qdash.api.services.agent_intervention.plan import PlanHistory, plan_identity
from qdash.api.services.agent_resume_policy import (
    PlanResumeFacts,
    node_budget_blocker,
    resume_blockers,
)
from qdash.api.services.agent_session_gate import in_flight_blockers
from qdash.datamodel.agent_session import AgentInterventionStatus

if TYPE_CHECKING:
    from qdash.repository.agent_intervention import AgentInterventionRecord
    from qdash.repository.agent_session import AgentSessionRecord


def intervention_resume_blockers(
    doc: AgentInterventionRecord,
    session: AgentSessionRecord,
    *,
    resume_node_id: str | None,
    expected_status: AgentInterventionStatus,
) -> list[str]:
    """Why a resume cannot happen now, in words an expert can act on."""
    plan: PlanResumeFacts | None = None
    checkpoint = doc.checkpoint
    if checkpoint is not None:
        binding = session.plan_binding
        history = PlanHistory.load(session, checkpoint)
        plan = PlanResumeFacts(
            checkpoint=checkpoint,
            approved=binding is not None and binding.get("identity") == plan_identity(checkpoint),
            history_errors=history.errors,
            node_visits=history.node_visits(checkpoint),
            node_executions=history.node_executions(checkpoint),
        )
    blockers = resume_blockers(
        intervention_id=doc.intervention_id,
        intervention_status=doc.status,
        expected_status=expected_status,
        session_status=session.status,
        active_intervention_id=session.active_intervention_id,
        action_count=session.action_count,
        max_actions=session.policy.max_actions,
        plan=plan,
        resume_node_id=resume_node_id,
    )
    # Read while the session is paused: no operation passes the execution gate between
    # this read and the update that resumes the session.
    blockers.extend(in_flight_blockers(doc.project_id, doc.session_id))
    return blockers


def resume_options(
    doc: AgentInterventionRecord, session: AgentSessionRecord
) -> list[AgentResumeOption]:
    """Every plan node with its visits, counted from the checkpoint and QDash's actions."""
    checkpoint = doc.checkpoint
    if checkpoint is None:
        return []
    node_visits = PlanHistory.load(session, checkpoint).node_visits(checkpoint)
    options = []
    for node in checkpoint.nodes:
        blocker = node_budget_blocker(checkpoint, node_visits, node.id)
        options.append(
            AgentResumeOption(
                node_id=node.id,
                task_name=node.task_name,
                visits=node_visits.get(node.id, 0),
                max_visits=checkpoint.max_node_visits,
                available=blocker is None,
                reason=blocker or "",
            )
        )
    return options


def page_path(doc: AgentInterventionRecord) -> str:
    """The QDash UI path of the intervention page."""
    return f"/agent-sessions/{doc.session_id}/interventions/{doc.intervention_id}"


def intervention_response(
    doc: AgentInterventionRecord, session: AgentSessionRecord
) -> AgentInterventionResponse:
    blockers: list[str] = []
    if doc.status == AgentInterventionStatus.OPEN:
        blockers = intervention_resume_blockers(
            doc, session, resume_node_id=None, expected_status=AgentInterventionStatus.OPEN
        )
    resume_command = None
    if doc.checkpoint is not None and doc.status in {
        AgentInterventionStatus.RESUME_AUTHORIZED,
        AgentInterventionStatus.RESUMED,
    }:
        resume_command = (
            "qdash-agent --profile PROFILE resume-plan "
            f"--session-id {doc.session_id} --intervention-id {doc.intervention_id}"
        )
    data = doc.model_dump()
    notification = AgentNotificationDeliveryResponse.model_validate(doc.notification.model_dump())
    return AgentInterventionResponse.model_validate(
        {
            **data,
            "notification": notification,
            "session_status": session.status,
            "session_state_version": session.state_version,
            "session_expires_at": session.expires_at,
            "actions_used": session.action_count,
            "max_actions": session.policy.max_actions,
            "can_resume": doc.status == AgentInterventionStatus.OPEN and not blockers,
            "resume_blockers": blockers,
            "resume_options": resume_options(doc, session),
            "resume_command": resume_command,
            "page_path": page_path(doc),
        }
    )
