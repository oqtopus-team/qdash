"""Unresolved evidence of a session's settled runs, and a person's answers that clear it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, cast

from fastapi import HTTPException

from qdash.api.services.agent_parameter_update.authority import (
    RESUMED_INTERVENTION_STATUSES,
    UNCERTAIN_ASSESSMENTS,
    action_label,
    session_decisions,
    utc,
)
from qdash.api.services.agent_parameter_update.evaluations import (
    evaluation_facts,
    evaluation_problem,
    evaluation_recorded_at,
)
from qdash.api.services.agent_session_gate import SETTLED_EXECUTION_STATUSES
from qdash.datamodel.agent_session import AgentInterventionDecision
from qdash.dbmodel.agent_session import AgentInterventionDocument

if TYPE_CHECKING:
    from qdash.api.services.agent_parameter_update.authority import CandidatesOf, EvaluationsOf
    from qdash.datamodel.agent_session import AgentParameterUpdatePolicy
    from qdash.dbmodel.agent_session import (
        AgentActionDocument,
        AgentDecisionDocument,
        AgentSessionDocument,
    )

# (intervention_id, answered_at) of each resume answer that cites an action.
Disposition = tuple[str, datetime]


def _dispositions(project_id: str, session_id: str) -> dict[str, list[Disposition]]:
    """A person's resume answers, by each run_task action the intervention cites.

    Only an intervention answered with ``resume`` counts, and it covers only the actions its
    attempts (or its own action reference) name; QDash checked those references when the
    intervention was opened.
    """
    interventions = cast(
        "list[AgentInterventionDocument]",
        AgentInterventionDocument.find({"project_id": project_id, "session_id": session_id}).run(),
    )
    covered: dict[str, list[Disposition]] = {}
    for item in interventions:
        response = item.response
        if (
            response is None
            or response.decision != AgentInterventionDecision.RESUME
            or item.status not in RESUMED_INTERVENTION_STATUSES
        ):
            continue
        answered = utc(response.responded_at)
        if answered is None:
            continue
        cited = {
            attempt.action_id
            for attempt in item.attempts
            if attempt.action_id is not None and attempt.action_id != ""
        }
        if item.action_id is not None and item.action_id != "":
            cited.add(item.action_id)
        for action_id in cited:
            covered.setdefault(action_id, []).append((item.intervention_id, answered))
    return covered


@dataclass(frozen=True)
class _ActionProblem:
    """Unresolved evidence of one action, and when its latest part was recorded.

    ``since`` is the latest time any of the action's problems was recorded: a person's answer
    clears the action only when it was given at or after ``since``, so an earlier answer never
    covers a later failure. ``since`` is None when QDash cannot tell when a problem was
    recorded; then no answer covers it.
    """

    detail: str | None
    since: datetime | None
    wait: str | None = None


def _action_problem(
    action: AgentActionDocument,
    *,
    decisions: list[AgentDecisionDocument],
    updates: AgentParameterUpdatePolicy | None,
    candidates_of: CandidatesOf,
    evaluations_of: EvaluationsOf,
) -> _ActionProblem | None:
    """The unresolved evidence of one settled run, or None.

    Every problem of the run is collected, not just the first one, and the latest time any
    of them was recorded becomes ``since``. An evaluation still pending or running makes the
    run wait; an evaluation that completed without both positive answers is unresolved
    evidence, like a failed one.
    """
    label = action_label(action)
    settled_at = utc(action.created_at)
    details: list[str] = []
    stamps: list[datetime | None] = []
    waiting: list[str] = []

    def stop(detail: str, at: datetime | None) -> None:
        details.append(detail)
        stamps.append(at)

    completed = action.execution_status == "completed"
    if not completed:
        stop(f"{label} did not complete ({action.execution_status})", settled_at)
    uncertain = [
        item
        for item in decisions
        if action.action_id in item.evidence_action_ids and item.assessment in UNCERTAIN_ASSESSMENTS
    ]
    stamps.extend(utc(item.recorded_at) for item in uncertain)
    if uncertain:
        latest = uncertain[-1]
        assessed = latest.assessment.value if latest.assessment is not None else ""
        details.append(f"{label} was assessed {assessed} (decision {latest.decision_id})")
    for evaluation in evaluations_of(action):
        problem = evaluation_problem(evaluation_facts(evaluation))
        if problem is None:
            continue
        if problem.kind == "wait":
            waiting.append(f"{problem.detail} ({label})")
            continue
        stop(f"{problem.detail} ({label})", evaluation_recorded_at(evaluation))
    if completed and updates is not None and action.task_name in updates.tasks:
        try:
            candidates = candidates_of(action.action_id)
        except HTTPException as exc:
            stop(f"The result of {label} cannot be read ({exc.detail})", settled_at)
        else:
            granted = [item for item in candidates if item.parameter_name in updates.parameters]
            if not granted:
                stop(
                    f"The result of {label} carries none of the approved update parameters "
                    f"({', '.join(updates.parameters)})",
                    settled_at,
                )
            for candidate in granted:
                if not candidate.accepted:
                    stop(
                        f"The {candidate.parameter_name} candidate of {label} was rejected "
                        f"({candidate.reason})",
                        settled_at,
                    )
    wait = waiting[0] if waiting else None
    if details:
        known = [stamp for stamp in stamps if stamp is not None]
        since = max(known) if known and len(known) == len(stamps) else None
        return _ActionProblem("; ".join(details), since, wait)
    if wait is not None:
        return _ActionProblem(None, None, wait)
    return None


@dataclass(frozen=True)
class EvidenceReview:
    """The session's settled runs, sorted into unresolved, resolved, and valid ones."""

    refusal: str | None
    resolved: frozenset[str]


def _unresolved_refusal(detail: str, action_id: str, since: datetime | None) -> str:
    untimed = (
        " QDash cannot tell when part of this evidence was recorded, so no answer "
        "covers it; end the session and start a new one after a person reviews it."
        if since is None
        else ""
    )
    return (
        f"{detail}. QDash stops this session's autonomous steps, commits, "
        "and applies until a person answers an intervention about it: call "
        f"qdash_request_agent_human with attemptActionIds [{action_id}]. "
        "Repeating the task, a new assessment, or an answer to an intervention "
        "that does not cite this action, or that was given before the latest "
        f"problem was recorded, does not clear it.{untimed}"
    )


def review_evidence(
    *,
    session: AgentSessionDocument,
    actions: list[AgentActionDocument],
    candidates_of: CandidatesOf,
    evaluations_of: EvaluationsOf,
) -> EvidenceReview:
    """Whether unresolved evidence stops the session, and which runs a person resolved.

    ``actions`` are the session's authorized run_task actions with fresh run status, oldest
    first. A run with unresolved evidence stops every autonomous step, commit, and apply of
    the session until a person answers an intervention that cites it with ``resume``.
    """
    decisions = session_decisions(session.project_id, session.session_id)
    dispositions = _dispositions(session.project_id, session.session_id)
    updates = session.policy.parameter_updates
    resolved: set[str] = set()
    for action in actions:
        if action.execution_status == "not_started" or (
            action.execution_status not in SETTLED_EXECUTION_STATUSES
        ):
            continue
        problem = _action_problem(
            action,
            decisions=decisions,
            updates=updates,
            candidates_of=candidates_of,
            evaluations_of=evaluations_of,
        )
        if problem is None:
            continue
        if problem.detail is not None:
            since = problem.since
            answered = since is not None and any(
                at >= since for _, at in dispositions.get(action.action_id, [])
            )
            if not answered:
                return EvidenceReview(
                    _unresolved_refusal(problem.detail, action.action_id, since),
                    frozenset(resolved),
                )
        if problem.wait is not None:
            return EvidenceReview(
                f"{problem.wait}; wait for it before the next autonomous step or update",
                frozenset(resolved),
            )
        resolved.add(action.action_id)
    return EvidenceReview(None, frozenset(resolved))
