"""The session's update authority, its shared constants, and stored-value helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from fastapi import HTTPException, status

from qdash.api.services.agent_session_gate import autonomous_session_refusal
from qdash.datamodel.agent_session import (
    AgentDecisionAssessment,
    AgentDecisionNextAction,
    AgentInterventionStatus,
    AgentParameterUpdatePolicy,
)
from qdash.dbmodel.agent_parameter_state import (
    StoredParameter,
    parameter_matches,
    read_parameter,
)
from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentCandidateCommitDocument,
    AgentDecisionDocument,
    AgentSessionDocument,
)
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from qdash.api.schemas.agent_session import AgentCandidateResponse
    from qdash.dbmodel.evaluation import EvaluationDocument

    CandidatesOf = Callable[[str], Sequence[AgentCandidateResponse]]
    EvaluationsOf = Callable[[AgentActionDocument], Sequence[EvaluationDocument]]

EVIDENCE_SCHEMA = "qdash.agent-update-evidence.v3"
# Where an autonomous run_task of a granted task records the stored values it measured from.
BASELINE_METADATA_KEY = "parameter_baseline"
# Next steps a pass decision may name when it leads to an update.
UPDATE_NEXT_ACTIONS = frozenset(
    {
        AgentDecisionNextAction.PROPOSE_COMMIT,
        AgentDecisionNextAction.NEXT_TASK,
        AgentDecisionNextAction.COMPLETE,
    }
)
UNCERTAIN_ASSESSMENTS = frozenset(
    {AgentDecisionAssessment.FAIL, AgentDecisionAssessment.INCONCLUSIVE}
)
# Evaluation statuses that are still producing evidence.
PENDING_EVALUATION_STATUSES = frozenset({"pending", "running"})
# The positive answers an evaluation must give before its result can ground an update.
RELIABLE_FIT = "reliable"
SUCCESS_DIAGNOSIS = "SUCCESS"
# Intervention states that hold a person's resume answer.
RESUMED_INTERVENTION_STATUSES = frozenset(
    {AgentInterventionStatus.RESUME_AUTHORIZED, AgentInterventionStatus.RESUMED}
)
# Commit statuses that hold, or are about to hold, a value.
LIVE_COMMIT_STATUSES = ("reserving", "committing", "committed")
EVIDENCE_NOTE = (
    "The pass assessment is the agent's reading of the result. QDash checked task "
    "completion, any numeric bounds and quality gates the session holds for this parameter "
    "and task, and the completion and diagnosis of any evaluation of the result; those are "
    "mechanical checks, not a scientific verdict. Bounds and gates are the values approved "
    "with the session; QDash does not verify where they came from."
)


def conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def utc(value: object) -> datetime | None:
    """A stored timestamp as an aware UTC datetime; QDash stores naive UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def iso(value: object) -> str | None:
    parsed = utc(value)
    return parsed.isoformat() if parsed is not None else None


def action_label(action: AgentActionDocument) -> str:
    qid = action.qids[0] if action.qids else "?"
    return f"{action.task_name} on {qid} (action {action.action_id})"


def update_authority(session: AgentSessionDocument, username: str) -> AgentParameterUpdatePolicy:
    """The session's update authority for ``username``, or a refusal.

    ``username`` is the request's authenticated user, never a value the agent supplies.
    """
    autonomous_session_refusal(session, username)
    updates = session.policy.parameter_updates
    if updates is None:
        raise conflict(
            "The session's approval did not grant parameter updates. Commit or apply with the "
            "reviewed call a person approves each time, or start a session whose approval "
            "grants them."
        )
    return updates


def session_decisions(project_id: str, session_id: str) -> list[AgentDecisionDocument]:
    return cast(
        "list[AgentDecisionDocument]",
        AgentDecisionDocument.find(
            {"project_id": project_id, "session_id": session_id},
            sort=[("recorded_at", SortDirection.ASCENDING)],
        ).run(),
    )


def record_baseline(
    session: AgentSessionDocument, task_name: str | None, qid: str | None
) -> dict[str, dict[str, object]] | None:
    """The stored granted values a granted task measures from, for the action's metadata."""
    updates = session.policy.parameter_updates
    if (
        updates is None
        or task_name is None
        or task_name == ""
        or qid is None
        or qid == ""
        or task_name not in updates.tasks
    ):
        return None
    baseline: dict[str, dict[str, object]] = {}
    for name in updates.parameters:
        stored = read_parameter(session.project_id, session.chip_id, qid, name)
        if stored is None:
            return None
        baseline[name] = stored.as_record()
    return baseline


def committed_value_is_stored(commit: AgentCandidateCommitDocument) -> bool:
    """Whether the qubit still stores exactly the value ``commit`` wrote."""
    if commit.after_snapshot is None:
        return False
    stored = read_parameter(commit.project_id, commit.chip_id, commit.qid, commit.parameter_name)
    return parameter_matches(stored, StoredParameter(present=True, value=commit.after_snapshot))
