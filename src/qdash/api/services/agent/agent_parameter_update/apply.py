"""The early check before a backend apply made under the session's update authority."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_parameter_update.authority import (
    committed_value_is_stored,
    conflict,
)
from qdash.api.services.agent.agent_parameter_update.evidence import review_evidence

if TYPE_CHECKING:
    from qdash.api.services.agent.agent_parameter_update.authority import (
        CandidatesOf,
        EvaluationsOf,
    )
    from qdash.datamodel.agent_session import AgentParameterUpdatePolicy
    from qdash.repository.agent_candidate_commit import CandidateCommitRecord
    from qdash.repository.agent_session import AgentActionRecord, AgentSessionRecord


def check_apply(
    *,
    session: AgentSessionRecord,
    updates: AgentParameterUpdatePolicy,
    commit: CandidateCommitRecord,
    session_run_tasks: list[AgentActionRecord],
    candidates_of: CandidatesOf,
    evaluations_of: EvaluationsOf,
) -> None:
    """Refuse an autonomous apply of anything but this authority's own current commit.

    This is an early refusal. The worker checks the stored value again while it holds the
    chip's apply lease, before and after it writes the files (``agent_candidate_apply``).
    """
    if not updates.apply_backend:
        raise conflict(
            "The session's approval granted commits but not backend applies; apply with the "
            "reviewed call a person approves"
        )
    if commit.authority != "session_policy" or commit.committed_by != session.created_by:
        raise conflict(
            "Only a commit made under the session's update authority is applied under it; "
            "apply a reviewed commit with the reviewed call"
        )
    if commit.backend_status != "not_started":
        raise conflict(
            f"A backend apply of commit {commit.commit_id} was already requested "
            f"({commit.backend_status}); a failed apply needs a person and the reviewed call"
        )
    review = review_evidence(
        session=session,
        actions=session_run_tasks,
        candidates_of=candidates_of,
        evaluations_of=evaluations_of,
    )
    if review.refusal is not None:
        raise conflict(review.refusal)
    if not committed_value_is_stored(commit):
        raise conflict(
            f"The stored {commit.parameter_name} of {commit.qid} is no longer the value commit "
            f"{commit.commit_id} wrote; nothing was applied"
        )
