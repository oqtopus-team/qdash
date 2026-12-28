"""Checks before a commit made under the session's update authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.api.services.agent.parameter_update.authority import (
    BASELINE_METADATA_KEY,
    EVIDENCE_NOTE,
    EVIDENCE_SCHEMA,
    LIVE_COMMIT_STATUSES,
    UNCERTAIN_ASSESSMENTS,
    UPDATE_NEXT_ACTIONS,
    conflict,
    iso,
    session_decisions,
)
from qdash.api.services.agent.parameter_update.evaluations import (
    EvaluationFacts,
    evaluation_facts,
    evaluation_problem,
)
from qdash.api.services.agent.parameter_update.evidence import review_evidence
from qdash.api.services.calibration_session.agent_gate import (
    SETTLED_EXECUTION_STATUSES,
    commit_repo,
)
from qdash.datamodel.agent_session import AgentDecisionAssessment, AgentEvaluationMode
from qdash.repository.agent_parameter_state import (
    StoredParameter,
    parameter_matches,
    read_parameter,
)

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import AgentCandidateResponse
    from qdash.api.services.agent.parameter_update.authority import (
        CandidatesOf,
        EvaluationsOf,
    )
    from qdash.datamodel.agent_session import AgentParameterUpdatePolicy
    from qdash.repository.agent_session import (
        AgentActionRecord,
        AgentDecisionRecord,
        AgentSessionRecord,
    )
    from qdash.repository.calibration_state import CalibrationStateStore


@dataclass(frozen=True)
class CommitGrounds:
    """What an autonomous commit rests on: its frozen evidence and the value it replaces."""

    evidence: dict[str, object]
    baseline: StoredParameter


def _refuse_outside_grant(
    updates: AgentParameterUpdatePolicy,
    action: AgentActionRecord,
    candidate: AgentCandidateResponse,
    task_name: str,
) -> None:
    if candidate.parameter_name not in updates.parameters:
        raise conflict(
            f"The session's approval does not grant updates of '{candidate.parameter_name}' "
            f"(granted: {', '.join(updates.parameters)})"
        )
    if task_name not in updates.tasks:
        raise conflict(
            f"The session's approval does not grant updates from {task_name} "
            f"(granted: {', '.join(updates.tasks)})"
        )
    if action.execution_status != "completed":
        raise conflict(
            f"Action {action.action_id} did not complete ({action.execution_status}); only a "
            "completed measurement can supply an update"
        )
    if not candidate.accepted:
        raise conflict(f"Candidate gate rejected the value: {candidate.reason}")


def _refuse_unsettled_or_superseded(
    action: AgentActionRecord,
    session_run_tasks: list[AgentActionRecord],
    task_name: str,
    qid: str,
) -> None:
    running = [
        other.action_id
        for other in session_run_tasks
        if other.execution_status != "not_started"
        and other.execution_status not in SETTLED_EXECUTION_STATUSES
    ]
    if running:
        raise conflict(
            f"Action {', '.join(running)} of the session is still running; wait for it before "
            "an update"
        )
    same_target = [
        other
        for other in session_run_tasks
        if other.task_name == task_name
        and qid in other.qids
        and other.execution_status in SETTLED_EXECUTION_STATUSES
        and other.execution_status != "not_started"
    ]
    if same_target and same_target[-1].action_id != action.action_id:
        raise conflict(
            f"Action {same_target[-1].action_id} measured {task_name} on {qid} after action "
            f"{action.action_id}; only the newest result of a task and qubit is committed"
        )


def _refuse_existing_commit(
    session: AgentSessionRecord,
    action: AgentActionRecord,
    candidate: AgentCandidateResponse,
) -> None:
    existing = commit_repo.find_live(
        session.project_id,
        session.session_id,
        action.action_id,
        candidate.parameter_name,
        statuses=LIVE_COMMIT_STATUSES,
    )
    if existing is not None:
        raise conflict(
            f"Candidate '{candidate.parameter_name}' of action {action.action_id} was already "
            f"committed (commit {existing.commit_id})"
        )


def _grounding_decision(
    session: AgentSessionRecord, action: AgentActionRecord, decision_id: str
) -> AgentDecisionRecord:
    """The session creator's explicit, current pass decision that cites ``action``."""
    decisions = session_decisions(session.project_id, session.session_id)
    decision = next((item for item in decisions if item.decision_id == decision_id), None)
    if decision is None:
        raise conflict(f"Decision '{decision_id}' is not a decision of this session")
    if decision.recorded_by != session.created_by:
        raise conflict("The decision was not recorded by the session's creator")
    if action.action_id not in decision.evidence_action_ids:
        raise conflict(
            f"Decision {decision_id} does not cite action {action.action_id} as its evidence"
        )
    if decision.assessment != AgentDecisionAssessment.PASS:
        assessed = decision.assessment.value if decision.assessment is not None else "not stated"
        raise conflict(
            f"Decision {decision_id} assessed the result as {assessed}; only an explicit pass "
            "can ground an update. Ask a person with an intervention instead."
        )
    if decision.next_action not in UPDATE_NEXT_ACTIONS:
        raise conflict(
            f"Decision {decision_id} chose {decision.next_action.value}, which does not lead "
            "to an update"
        )
    if any(item.supersedes_decision_id == decision_id for item in decisions):
        raise conflict(f"Decision {decision_id} was superseded by a later decision")
    citing = [item for item in decisions if action.action_id in item.evidence_action_ids]
    uncertain = [item for item in citing if item.assessment in UNCERTAIN_ASSESSMENTS]
    if uncertain:
        first = uncertain[0]
        raise conflict(
            f"Decision {first.decision_id} assessed action {action.action_id} as "
            f"{first.assessment.value if first.assessment is not None else ''}; a failed or "
            "uncertain result is never committed under the session's authority, even after a "
            "person answers. Ask a person with an intervention."
        )
    position = citing.index(decision)
    if any(item.assessment != AgentDecisionAssessment.PASS for item in citing[position + 1 :]):
        raise conflict(
            f"A decision recorded after {decision_id} cites action {action.action_id} without "
            "a pass assessment"
        )
    return decision


def _supporting_evaluations(
    session: AgentSessionRecord, action: AgentActionRecord, evaluations_of: EvaluationsOf
) -> list[EvaluationFacts]:
    """The facts of every evaluation of the result, each of which must support the update.

    This holds whatever the session's evaluation mode; a required mode also needs at least one.
    """
    facts = [evaluation_facts(evaluation) for evaluation in evaluations_of(action)]
    if session.policy.evaluation == AgentEvaluationMode.REQUIRED and not facts:
        raise conflict(
            f"The session requires an evaluation of each result before an update, and "
            f"action {action.action_id} has none. Evaluate its figure with qcal_evaluate "
            "and commit after a completed evaluation with a reliable fit and a SUCCESS "
            "diagnosis, or ask a person."
        )
    for item in facts:
        problem = evaluation_problem(item)
        if problem is None:
            continue
        if problem.kind == "wait":
            raise conflict(f"{problem.detail}; wait for it before an update")
        if problem.kind == "insufficient":
            raise conflict(
                f"{problem.detail}. Only a completed evaluation with a reliable fit and a "
                "SUCCESS diagnosis supports an update under the session's authority; ask a "
                "person or commit with the reviewed call."
            )
        raise conflict(
            f"{problem.detail}; the result is never committed under the session's authority. "
            "Ask a person with an intervention."
        )
    return facts


def _unchanged_baseline(
    session: AgentSessionRecord,
    action: AgentActionRecord,
    candidate: AgentCandidateResponse,
    qid: str,
    calibration_state: CalibrationStateStore,
) -> StoredParameter:
    """The stored value recorded at proposal, refused unless the qubit still stores it."""
    recorded = action.metadata.get(BASELINE_METADATA_KEY)
    baseline = StoredParameter.from_record(
        recorded.get(candidate.parameter_name) if isinstance(recorded, dict) else None
    )
    if baseline is None:
        raise conflict(
            f"Action {action.action_id} recorded no stored {candidate.parameter_name} when it "
            "was proposed, so QDash cannot tell whether its result is stale; commit it with "
            "the reviewed call or measure again"
        )
    current = read_parameter(
        session.project_id,
        session.chip_id,
        qid,
        candidate.parameter_name,
        store=calibration_state,
    )
    if not parameter_matches(current, baseline):
        raise conflict(
            f"The stored {candidate.parameter_name} of {qid} changed after action "
            f"{action.action_id} was proposed; its result may be stale. Measure again."
        )
    return baseline


def _commit_evidence(
    *,
    session: AgentSessionRecord,
    updates: AgentParameterUpdatePolicy,
    action: AgentActionRecord,
    candidate: AgentCandidateResponse,
    decision: AgentDecisionRecord,
    facts: list[EvaluationFacts],
) -> dict[str, object]:
    mode = session.policy.evaluation
    return {
        "schema": EVIDENCE_SCHEMA,
        "authority": {
            "kind": "session_policy",
            "granted_by": session.created_by,
            "parameters": list(updates.parameters),
            "tasks": list(updates.tasks),
            "apply_backend": updates.apply_backend,
        },
        "assessment": {
            "provenance": "agent_reported",
            "decision_id": decision.decision_id,
            # _grounding_decision refused anything but an explicit pass.
            "assessment": AgentDecisionAssessment.PASS.value,
            "next_action": decision.next_action.value,
            "recorded_by": decision.recorded_by,
            "recorded_at": iso(decision.recorded_at),
            "interpretation": decision.interpretation[:1000],
            "evaluation_ids": list(decision.evaluation_ids),
            # The model the decision's host reported (client reported, not verified).
            "model": decision.model.model_dump(mode="json") if decision.model else None,
        },
        "gates": {
            "provenance": "server_computed",
            "execution_status": action.execution_status,
            "task_result_status": "completed",
            "task_result_id": candidate.task_id,
            "candidate_accepted": True,
            "candidate_reason": candidate.reason,
            # session_bounds, or task_checks for a granted parameter without numeric bounds.
            "acceptance_basis": (
                candidate.acceptance_basis.value if candidate.acceptance_basis is not None else None
            ),
            # The task definition's own checks, enforced by the workflow before the result
            # could complete; their numeric thresholds are not part of the task catalog.
            "task_checks": {"source": "task_definition", "enforced_by": "workflow"},
            "minimum": candidate.minimum,
            "maximum": candidate.maximum,
            "quality_metrics": dict(candidate.quality_metrics),
            # Exactly the gates this result was checked against: its task's gates and any
            # legacy session-wide gate, never another task's.
            "applied_quality_gates": [
                gate.model_dump(mode="json") for gate in candidate.applied_quality_gates
            ],
            "stored_value_unchanged_since_proposal": True,
        },
        # "supported": each one completed with a reliable fit and a SUCCESS diagnosis and no
        # reviewer disagreed. Without one: "not_requested" when the session's mode is off,
        # "none" for a session approved before evaluation modes existed.
        "evaluation_mode": mode.value if mode is not None else None,
        "evaluation_state": (
            "supported" if facts else "not_requested" if mode == AgentEvaluationMode.OFF else "none"
        ),
        "evaluations": facts,
        "note": EVIDENCE_NOTE,
    }


def check_commit(
    *,
    session: AgentSessionRecord,
    updates: AgentParameterUpdatePolicy,
    action: AgentActionRecord,
    candidate: AgentCandidateResponse,
    decision_id: str,
    session_run_tasks: list[AgentActionRecord],
    candidates_of: CandidatesOf,
    evaluations_of: EvaluationsOf,
    calibration_state: CalibrationStateStore,
) -> CommitGrounds:
    """Refuse an autonomous commit QDash cannot ground; else what to freeze with it.

    ``calibration_state`` is the store the commit writes to, so the staleness check reads it.
    """
    task_name = action.task_name or ""
    qid = action.qids[0] if action.qids else ""
    _refuse_outside_grant(updates, action, candidate, task_name)
    _refuse_unsettled_or_superseded(action, session_run_tasks, task_name, qid)
    _refuse_existing_commit(session, action, candidate)
    decision = _grounding_decision(session, action, decision_id)
    facts = _supporting_evaluations(session, action, evaluations_of)
    review = review_evidence(
        session=session,
        actions=session_run_tasks,
        candidates_of=candidates_of,
        evaluations_of=evaluations_of,
    )
    if review.refusal is not None:
        raise conflict(review.refusal)
    baseline = _unchanged_baseline(session, action, candidate, qid, calibration_state)
    evidence = _commit_evidence(
        session=session,
        updates=updates,
        action=action,
        candidate=candidate,
        decision=decision,
        facts=facts,
    )
    return CommitGrounds(evidence=evidence, baseline=baseline)


def check_required_evaluation(
    session: AgentSessionRecord,
    action: AgentActionRecord,
    evaluations_of: EvaluationsOf,
) -> None:
    """Refuse a reviewed commit of a ``required`` session without a supporting evaluation.

    A person approves a reviewed commit, but the approved session still asked for an
    evaluation of every result before it is committed: a missing, pending, failed, disputed,
    or negative one refuses the commit. Sessions in other modes are unaffected.
    """
    if session.policy.evaluation != AgentEvaluationMode.REQUIRED:
        return
    facts = [evaluation_facts(evaluation) for evaluation in evaluations_of(action)]
    if not facts:
        raise conflict(
            f"The session requires an evaluation of each result before a commit, and action "
            f"{action.action_id} has none. Evaluate its figure with qcal_evaluate first."
        )
    for item in facts:
        problem = evaluation_problem(item)
        if problem is not None:
            raise conflict(
                f"{problem.detail}; the session requires a completed evaluation with a "
                "reliable fit and a SUCCESS diagnosis before a commit."
            )
