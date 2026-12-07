"""Gate the numeric outputs of an action's result and read the commits made from them."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from qdash.api.schemas.agent_session import (
    AgentCandidateResponse,
    CandidateGateResponse,
    ListAgentCandidatesResponse,
)
from qdash.api.services.agent_session.candidate_gate import evaluate_numeric_candidate
from qdash.api.services.agent_session.mappers import (
    candidate_commit_response,
    candidate_set_commit_response,
)
from qdash.api.services.agent_session.records import (
    get_action_document,
    refresh_action_execution,
)
from qdash.api.services.agent_session_gate import load_agent_session, operation_refusal
from qdash.datamodel.agent_session import (
    AgentActionDecision,
    AgentActionType,
    AgentCandidateAcceptanceBasis,
    AgentCandidateRejection,
)
from qdash.dbmodel.agent_session import (
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
)
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.api.schemas.agent_session import (
        AgentCandidateCommitResponse,
        AgentCandidateSetCommitResponse,
        EvaluateCandidateGateRequest,
    )
    from qdash.dbmodel.agent_session import AgentSessionDocument

CandidateParameter = tuple[str, float, float, str, str]
"""``(parameter_name, value, error, unit, value_type)`` of one numeric task output."""


def evaluate_candidate_gate(
    *, project_id: str, session_id: str, body: EvaluateCandidateGateRequest
) -> CandidateGateResponse:
    """Evaluate a candidate against immutable session bounds without writing state."""
    session = load_agent_session(project_id, session_id)
    operation_refusal(session)

    bounds = session.policy.allowed_overrides.get(body.parameter_name)
    if bounds is None:
        return CandidateGateResponse(
            session_id=session_id,
            parameter_name=body.parameter_name,
            value=body.value,
            accepted=False,
            reason=f"Parameter '{body.parameter_name}' is not allowed by the session policy",
        )

    decision = evaluate_numeric_candidate(
        body.value, minimum=bounds.minimum, maximum=bounds.maximum
    )
    return CandidateGateResponse(
        session_id=session_id,
        parameter_name=body.parameter_name,
        value=body.value,
        accepted=decision.accepted,
        reason=decision.reason,
        minimum=bounds.minimum,
        maximum=bounds.maximum,
    )


def candidate_parameter(source_name: str, raw: object) -> CandidateParameter | None:
    """The finite numeric value of a task output, bare or in a parameter dict; else None."""
    parameter_name = source_name
    error = 0.0
    unit = ""
    value_type = "float"
    value: object = raw

    if isinstance(raw, dict):
        parameter_name = str(raw.get("parameter_name") or source_name)
        value = raw.get("value")
        error_value = raw.get("error", 0.0)
        if isinstance(error_value, (int, float)) and not isinstance(error_value, bool):
            error = float(error_value)
        unit = str(raw.get("unit") or "")
        value_type = str(raw.get("value_type") or "float")

    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    numeric_value = float(value)
    if not math.isfinite(numeric_value):
        return None
    return parameter_name, numeric_value, error, unit, value_type


def gate_task_result(
    session: AgentSessionDocument,
    action_id: str,
    task_result: TaskResultHistoryDocument,
) -> list[AgentCandidateResponse]:
    """Gate each numeric output of a task result against the session's immutable policy.

    The result is a function of the task result and the session policy only, so the audit
    timeline recomputes it without storing a second copy.
    """
    # Only this task's gates (and legacy session-wide ones) apply to its result.
    gates = session.policy.quality_gates_for(task_result.name)
    updates = session.policy.parameter_updates
    granted = (
        set(updates.parameters)
        if updates is not None and task_result.name in updates.tasks
        else set()
    )
    items: list[AgentCandidateResponse] = []
    for source_name, raw in sorted(task_result.output_parameters.items()):
        candidate = candidate_parameter(source_name, raw)
        if candidate is None:
            continue
        parameter_name, value, error, unit, value_type = candidate
        bounds = session.policy.allowed_overrides.get(parameter_name)
        basis: AgentCandidateAcceptanceBasis | None = None
        rejection: AgentCandidateRejection | None = None
        minimum = None
        maximum = None
        if bounds is None and parameter_name in granted:
            # A granted parameter without bounds: only the task's own completion checks
            # (a completed result) and the quality gates below decide.
            accepted = True
            basis = AgentCandidateAcceptanceBasis.TASK_CHECKS
            reason = "candidate passed its task's completion checks; no numeric bounds"
        elif bounds is None:
            # An output outside the session's scope, such as an incidental estimate of a
            # task whose granted output is another parameter. It says nothing about the
            # result or its other candidates.
            accepted = False
            rejection = AgentCandidateRejection.NOT_IN_SCOPE
            reason = (
                f"Parameter '{parameter_name}' is not allowed by the session policy: not "
                f"granted from {task_result.name} and no approved bounds. Staged for "
                "reference only; not evidence against this result or its other candidates"
            )
        else:
            decision = evaluate_numeric_candidate(
                value, minimum=bounds.minimum, maximum=bounds.maximum
            )
            accepted = decision.accepted
            reason = decision.reason
            minimum = bounds.minimum
            maximum = bounds.maximum
            if accepted:
                basis = AgentCandidateAcceptanceBasis.SESSION_BOUNDS
            else:
                rejection = AgentCandidateRejection.OUTSIDE_BOUNDS

        if accepted:
            for gate in gates:
                where = (
                    f"for task '{task_result.name}'"
                    if gate.task_name is not None
                    else "by the session-wide gate"
                )
                metric_value = task_result.quality_metrics.get(gate.metric_name)
                if metric_value is None:
                    accepted = False
                    reason = f"Required quality metric '{gate.metric_name}' {where} is missing"
                    break
                quality_decision = evaluate_numeric_candidate(
                    metric_value, minimum=gate.minimum, maximum=gate.maximum
                )
                if not quality_decision.accepted:
                    accepted = False
                    reason = (
                        f"Quality metric '{gate.metric_name}' {where} {quality_decision.reason}"
                    )
                    break
            else:
                if gates:
                    reason = (
                        "candidate passed deterministic bounds and quality gates"
                        if basis == AgentCandidateAcceptanceBasis.SESSION_BOUNDS
                        else "candidate passed its task's completion checks and quality "
                        "gates; no numeric bounds"
                    )
            if not accepted:
                basis = None
                rejection = AgentCandidateRejection.QUALITY_GATE

        items.append(
            AgentCandidateResponse(
                session_id=session.session_id,
                action_id=action_id,
                execution_id=task_result.execution_id,
                task_id=task_result.task_id,
                task_name=task_result.name,
                qid=task_result.qid,
                source_parameter_name=source_name,
                parameter_name=parameter_name,
                value=value,
                error=error,
                unit=unit,
                value_type=value_type,
                quality_metrics=dict(task_result.quality_metrics),
                applied_quality_gates=[gate.model_copy() for gate in gates],
                acceptance_basis=basis,
                accepted=accepted,
                rejection=rejection,
                reason=reason,
                minimum=minimum,
                maximum=maximum,
            )
        )

    return items


def list_action_candidates(
    *, project_id: str, session_id: str, action_id: str
) -> ListAgentCandidatesResponse:
    """Read numeric candidates from the authoritative result of one agent action."""
    session = load_agent_session(project_id, session_id)
    action = get_action_document(project_id, session_id, action_id)
    if action.decision != AgentActionDecision.AUTHORIZED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Candidates are only available for authorized actions",
        )
    if action.action_type != AgentActionType.RUN_TASK or action.task_name is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Candidates are only available for run_task actions",
        )
    if action.operation_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent action has not produced an operation",
        )
    if len(action.qids) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Candidate extraction supports exactly one target qid",
        )

    action = refresh_action_execution(action)
    if action.execution_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="QDash execution for the agent operation is not available yet",
        )
    task_result = TaskResultHistoryDocument.find_one(
        {
            "project_id": project_id,
            "execution_id": action.execution_id,
            "name": action.task_name,
            "qid": action.qids[0],
        },
        sort=[("end_at", SortDirection.DESCENDING)],
    ).run()
    if task_result is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Authoritative task result is not available yet",
        )
    if task_result.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Authoritative task result is not completed: {task_result.status}",
        )
    if task_result.chip_id != session.chip_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Task result chip does not match the agent session",
        )

    items = gate_task_result(session, action_id, task_result)
    return ListAgentCandidatesResponse(items=items, total=len(items))


def candidates_reader(
    project_id: str,
    session_id: str,
    list_candidates: Callable[..., ListAgentCandidatesResponse],
) -> Callable[[str], list[AgentCandidateResponse]]:
    """Read an action's gated candidates with ``list_candidates``; raises when unreadable."""

    def read(action_id: str) -> list[AgentCandidateResponse]:
        return list_candidates(
            project_id=project_id, session_id=session_id, action_id=action_id
        ).items

    return read


def get_candidate_set_commit(
    *, project_id: str, session_id: str, commit_id: str
) -> AgentCandidateSetCommitResponse:
    """Return one audited candidate-set commit."""
    load_agent_session(project_id, session_id)
    commit = AgentCandidateSetCommitDocument.find_one(
        {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
    ).run()
    if commit is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent candidate set commit '{commit_id}' not found",
        )
    return candidate_set_commit_response(commit)


def get_candidate_commit(
    *, project_id: str, session_id: str, commit_id: str
) -> AgentCandidateCommitResponse:
    """Return one candidate commit and its worker-side apply state."""
    load_agent_session(project_id, session_id)
    commit = AgentCandidateCommitDocument.find_one(
        {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
    ).run()
    if commit is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent candidate commit '{commit_id}' not found",
        )
    return candidate_commit_response(commit)
