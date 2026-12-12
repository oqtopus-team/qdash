"""The chronological events of one agent session, built from its records.

Each builder turns one family of records into events; ``build_session_timeline`` collects them
and puts them in their stable order. Events are read, never stored, so the same records always
give the same timeline.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.api.schemas.agent_session import AgentAuditEvent
from qdash.api.services.agent_session.audit_commit_events import (
    backend_apply_events,
    candidate_commit_events,
    candidate_set_commit_events,
)
from qdash.api.services.agent_session.audit_records import (
    SessionAuditRecords,
    evaluation_facts,
    event_time,
    measurement_facts,
)
from qdash.api.services.agent_session_gate import given
from qdash.api.services.audit_timeline import bounded_text, number_events, recorded_model, utc
from qdash.datamodel.agent_session import (
    AgentActionDecision,
    AgentActionType,
    AgentSessionStatus,
)

if TYPE_CHECKING:
    from qdash.repository.agent_intervention import AgentInterventionRecord
    from qdash.repository.agent_session import AgentActionRecord, AgentSessionRecord

# Order of events that share a timestamp: cause before effect.
KIND_RANK = {
    "session_created": 0,
    "action_proposed": 1,
    "measurement": 2,
    "evaluation": 3,
    "decision": 4,
    "intervention_opened": 5,
    "candidate_commit": 6,
    "candidate_set_commit": 7,
    "backend_apply": 8,
    "intervention_response": 9,
    "intervention_resumed": 10,
    "resume_outcome": 11,
}


def session_events(session: AgentSessionRecord) -> list[AgentAuditEvent]:
    """The session's approval and, once stopped, its stop."""
    identity: dict[str, Any] = {
        name: getattr(session, name) or None
        for name in ("skill_name", "skill_version", "skill_hash")
    }
    identity["model"] = session.model.model_dump(mode="json") if session.model else None
    events = [
        AgentAuditEvent(
            sequence=0,
            event_id=f"session_created:{session.session_id}",
            state_version=0,
            at=event_time(session.created_at),
            kind="session_created",
            summary=(
                f"{session.created_by} approved a session on {session.chip_id} for "
                f"{', '.join(session.policy.qids)} ({session.policy.autonomy.value})"
            ),
            actor=session.created_by,
            actor_kind="human",
            provenance="server_record",
            model=session.model,
            missing=[name for name, value in identity.items() if value is None],
            data={
                "policy": session.policy.model_dump(mode="json"),
                "expires_at": utc(session.expires_at),
                # Reported by the client that created the session.
                "client_reported_identity": identity,
            },
        )
    ]
    stop = session.stop
    if stop is not None:
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"session_stopped:{session.session_id}",
                state_version=stop.state_version,
                at=event_time(stop.stopped_at),
                kind="session_stopped",
                summary=f"{stop.stopped_by} stopped the session: {bounded_text(stop.reason, 200)}",
                actor=stop.stopped_by,
                actor_kind="human",
                provenance="human_reported",
                status=AgentSessionStatus.CANCELLED.value,
                data={
                    "reason": stop.reason,
                    "status_before": stop.status_before.value,
                    "note": (
                        "The stop ended the session's authority; it did not cancel a "
                        "measurement, commit, or backend apply already in progress."
                    ),
                },
            )
        )
    return events


def _action_target(action: AgentActionRecord) -> str:
    task_name = action.task_name
    return f"{task_name} on {', '.join(action.qids)}" if given(task_name) else ""


def _action_summary(action: AgentActionRecord, rejected: bool) -> str:
    target = _action_target(action)
    if action.action_type == AgentActionType.RUN_TASK:
        return (
            f"Rejected {target}: {action.reason} (not executed)"
            if rejected
            else f"Authorized {target}"
        )
    if action.action_type == AgentActionType.REQUEST_HUMAN:
        return "Rejected a request for an expert" if rejected else "Asked for an expert"
    return "Rejected completing the session" if rejected else "Completed the session"


def action_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each action the agent proposed, with QDash's authorization of it."""
    session = records.session
    events: list[AgentAuditEvent] = []
    for action in records.actions:
        action_model = recorded_model(action.metadata.get("model"))
        submitted_by = action.metadata.get("submitted_by")
        autonomous = bool(action.metadata.get("autonomous", False))
        actor = submitted_by or (session.created_by if autonomous else None)
        rejected = action.decision == AgentActionDecision.REJECTED
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"action_proposed:{action.action_id}",
                state_version=action.state_version_before,
                at=event_time(action.created_at),
                kind="action_proposed",
                summary=_action_summary(action, rejected),
                actor=actor,
                actor_kind="agent",
                provenance="server_record",
                status=action.decision.value,
                action_id=action.action_id,
                task_name=action.task_name,
                qid=action.qids[0] if len(action.qids) == 1 else None,
                intervention_id=action.metadata.get("intervention_id"),
                model=action_model,
                missing=([] if given(actor) else ["actor"]) + ([] if action_model else ["model"]),
                data={
                    "action_type": action.action_type.value,
                    "qids": list(action.qids),
                    "requested_overrides": dict(action.parameter_overrides),
                    "intent": action.diagnosis,
                    "agent_reported_fields": ["intent"] if action.diagnosis else [],
                    "authorization": action.decision.value,
                    "authorization_reason": action.reason,
                    "autonomous": autonomous,
                    "repeat_of_action_id": action.metadata.get("repeat_of_action_id"),
                    "state_version_before": action.state_version_before,
                    "state_version_after": action.state_version_after,
                    "dispatch_status": action.execution_status,
                },
            )
        )
    return events


def measurement_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each dispatched task action's measurement, with its current status."""
    decided = {
        action_id for decision in records.decisions for action_id in decision.evidence_action_ids
    }
    events: list[AgentAuditEvent] = []
    for action in records.actions:
        if action.action_type != AgentActionType.RUN_TASK:
            continue
        if action.decision == AgentActionDecision.REJECTED:
            continue
        if action.execution_status == "not_started" and not given(action.operation_id):
            continue
        facts, missing = measurement_facts(records, action)
        execution_status = facts["execution_status"]
        if execution_status in {"completed", "failed"} and action.action_id not in decided:
            missing.append("decision")
        outputs = facts.get("outputs") or {}
        accepted = [row["parameter_name"] for row in facts.get("gate", []) if row["accepted"]]
        detail = (f"; outputs {', '.join(sorted(outputs)[:6])}" if outputs else "") + (
            f"; gate accepted {', '.join(accepted)}" if accepted else ""
        )
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"measurement:{action.action_id}",
                state_version=action.state_version_after,
                # The dispatch time is fixed once set, so the event keeps its place.
                at=event_time(
                    action.dispatch_reserved_at or facts.get("started_at") or action.created_at
                ),
                kind="measurement",
                summary=f"{_action_target(action)}: {execution_status}{detail}",
                actor=records.session.created_by,
                actor_kind="worker",
                provenance="server_record",
                status=execution_status,
                status_is_current=True,
                action_id=action.action_id,
                execution_id=facts.get("execution_id"),
                task_id=facts.get("task_id"),
                task_name=action.task_name,
                qid=action.qids[0] if action.qids else None,
                missing=missing,
                data=dict(facts),
            )
        )
    return events


def evaluation_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each evaluation of a session task result, as the evaluator reported it."""
    task_versions = {
        result.task_id: action.state_version_after
        for action in records.actions
        if (result := records.task_results.get(action.action_id)) is not None
    }
    events: list[AgentAuditEvent] = []
    for evaluation in records.evaluations:
        facts = evaluation_facts(evaluation)
        diagnosed = facts["diagnosis"].get("status")
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"evaluation:{evaluation.evaluation_id}",
                state_version=task_versions.get(evaluation.task_id, 0),
                at=event_time(evaluation.requested_at),
                kind="evaluation",
                summary=(
                    f"Evaluation of {evaluation.task_name} on {evaluation.qid}: "
                    f"{evaluation.status}"
                    + (f" ({diagnosed})" if isinstance(diagnosed, str) else "")
                ),
                actor=None,
                actor_kind="agent",
                provenance="evaluator_reported",
                status=evaluation.status,
                status_is_current=True,
                execution_id=evaluation.execution_id or None,
                task_id=evaluation.task_id,
                task_name=evaluation.task_name,
                qid=evaluation.qid,
                evaluation_id=evaluation.evaluation_id,
                data=dict(facts),
            )
        )
    return events


def decision_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each decision the agent recorded, marked superseded once a later one corrects it."""
    superseded_by = {
        decision.supersedes_decision_id: decision.decision_id
        for decision in records.decisions
        if given(decision.supersedes_decision_id)
    }
    events: list[AgentAuditEvent] = []
    for decision in records.decisions:
        stated = decision.assessment.value if decision.assessment is not None else None
        assessment = "not stated" if stated is None else stated
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"decision:{decision.decision_id}",
                state_version=decision.session_state_version_at_record,
                at=event_time(decision.recorded_at),
                kind="decision",
                summary=(
                    f"Assessed {assessment}; next {decision.next_action.value}"
                    + (f": {decision.next_detail}" if decision.next_detail else "")
                ),
                actor=decision.recorded_by,
                actor_kind="agent",
                provenance="agent_reported",
                status="superseded" if decision.decision_id in superseded_by else "recorded",
                action_id=decision.evidence_action_ids[0] if decision.evidence_action_ids else None,
                intervention_id=decision.intervention_id,
                decision_id=decision.decision_id,
                model=decision.model,
                missing=([] if stated is not None else ["assessment"])
                + ([] if decision.model else ["model"]),
                data={
                    "assessment": stated,
                    "interpretation": decision.interpretation,
                    "next_action": decision.next_action.value,
                    "next_detail": decision.next_detail,
                    "evidence_action_ids": decision.evidence_action_ids,
                    "evaluation_ids": decision.evaluation_ids,
                    "next_action_id": decision.next_action_id,
                    "supersedes_decision_id": decision.supersedes_decision_id,
                    "superseded_by_decision_id": superseded_by.get(decision.decision_id),
                    "session_status_at_record": decision.session_status_at_record,
                    "session_state_version_at_record": decision.session_state_version_at_record,
                    "evidence_snapshot": decision.evidence_snapshot,
                },
            )
        )
    return events


def _intervention_opened_event(item: AgentInterventionRecord) -> AgentAuditEvent:
    return AgentAuditEvent(
        sequence=0,
        event_id=f"intervention_opened:{item.intervention_id}",
        state_version=item.session_state_version_at_open,
        at=event_time(item.created_at),
        kind="intervention_opened",
        summary=f"Asked an expert ({item.reason.value}): {bounded_text(item.question, 200)}",
        actor=item.created_by,
        actor_kind="agent",
        provenance="agent_reported",
        status=item.status.value,
        status_is_current=True,
        action_id=item.action_id,
        task_name=item.task_name,
        qid=item.qids[0] if len(item.qids) == 1 else None,
        intervention_id=item.intervention_id,
        model=item.model,
        missing=[] if item.model else ["model"],
        data={
            "reason": item.reason.value,
            "summary": item.summary,
            "question": item.question,
            "qids": list(item.qids),
            "node_id": item.node_id,
            "attempts": [attempt.model_dump(mode="json") for attempt in item.attempts],
            "previous_intervention_id": item.previous_intervention_id,
            "pauses_session": item.pauses_session,
            "session_status_at_open": item.session_status_at_open.value,
            "plan_hash": item.plan_hash or None,
            "stopped_node_id": item.checkpoint.stopped_node_id if item.checkpoint else None,
            "notification_status": item.notification.status.value,
        },
    )


def _intervention_follow_up_events(item: AgentInterventionRecord) -> list[AgentAuditEvent]:
    """The expert's response, the runner's resume, and how the resumed run ended."""
    events: list[AgentAuditEvent] = []
    response = item.response
    answered_version = (
        response.expected_state_version
        if response is not None
        else item.session_state_version_at_open
    )
    if response is not None:
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"intervention_response:{response.response_id}",
                state_version=response.expected_state_version,
                at=event_time(response.responded_at),
                kind="intervention_response",
                summary=(
                    f"{response.responded_by} chose {response.decision.value}"
                    + (f": {bounded_text(response.guidance, 200)}" if response.guidance else "")
                ),
                actor=response.responded_by,
                actor_kind="human",
                provenance="human_reported",
                status=response.decision.value,
                intervention_id=item.intervention_id,
                data={
                    "decision": response.decision.value,
                    "guidance": response.guidance,
                    "resume_node_id": response.resume_node_id,
                    "note": "Guidance is evidence for the agent; it grants no new scope.",
                },
            )
        )
    if item.resumed_at is not None:
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"intervention_resumed:{item.intervention_id}",
                state_version=answered_version,
                at=event_time(item.resumed_at),
                kind="intervention_resumed",
                summary=f"The runner of {item.resumed_by or 'an unknown user'} resumed",
                actor=item.resumed_by,
                actor_kind="agent",
                provenance="server_record",
                intervention_id=item.intervention_id,
                missing=[] if given(item.resumed_by) else ["actor"],
            )
        )
    outcome = item.resume_outcome
    if outcome is not None:
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"resume_outcome:{item.intervention_id}",
                state_version=answered_version,
                at=event_time(outcome.recorded_at),
                kind="resume_outcome",
                summary=f"The resumed run ended: {outcome.transition}",
                actor=outcome.recorded_by,
                actor_kind="agent",
                provenance="agent_reported",
                status=outcome.transition,
                intervention_id=item.intervention_id,
                data={
                    "transition": outcome.transition,
                    "reason": outcome.reason,
                    "follow_up_intervention_id": outcome.follow_up_intervention_id,
                },
            )
        )
    return events


def intervention_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each intervention the agent opened, and what followed it."""
    events: list[AgentAuditEvent] = []
    for item in records.interventions:
        events.append(_intervention_opened_event(item))
        events.extend(_intervention_follow_up_events(item))
    return events


def build_session_timeline(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Every event of the session, in stable chronological order."""
    events = [
        *session_events(records.session),
        *action_events(records),
        *measurement_events(records),
        *evaluation_events(records),
        *decision_events(records),
        *intervention_events(records),
        *candidate_commit_events(records),
        *candidate_set_commit_events(records),
        *backend_apply_events(records),
    ]
    number_events(events, KIND_RANK)
    return events
