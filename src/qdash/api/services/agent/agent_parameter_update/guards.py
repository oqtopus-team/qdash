"""Refusals of a session's next autonomous step, and the pause that blocks another session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.services.agent.agent_parameter_update.authority import action_label
from qdash.api.services.agent.agent_parameter_update.evidence import review_evidence
from qdash.api.services.calibration_session.agent_gate import (
    IN_FLIGHT_BACKEND_STATUSES,
    commit_repo,
    session_repo,
)

if TYPE_CHECKING:
    from qdash.api.services.agent.agent_parameter_update.authority import (
        CandidatesOf,
        EvaluationsOf,
    )
    from qdash.repository.agent_candidate_commit import CandidateCommitRecord
    from qdash.repository.agent_session import AgentActionRecord, AgentSessionRecord


def dependency_refusal(
    *,
    session: AgentSessionRecord,
    actions: list[AgentActionRecord],
    task_name: str,
    qid: str,
    candidates_of: CandidatesOf,
    resolved: frozenset[str],
    commits: list[CandidateCommitRecord],
) -> str | None:
    """Why a step of ``task_name`` on ``qid`` waits for an earlier update, or None.

    Only the newest completed result of each other granted task on the qubit counts. A result
    a person resolved after unresolved evidence carries no update to wait for. A valid result
    waits until its accepted granted candidates are committed and, with ``apply_backend``,
    applied; no answer from a person skips that.
    """
    updates = session.policy.parameter_updates
    if updates is None:
        return None
    latest: dict[str, AgentActionRecord] = {}
    for action in actions:
        if (
            action.task_name is not None
            and action.task_name != ""
            and action.task_name != task_name
            and action.task_name in updates.tasks
            and qid in action.qids
            and action.execution_status == "completed"
        ):
            latest[action.task_name] = action
    for action in latest.values():
        if action.action_id in resolved:
            continue
        label = action_label(action)
        candidates = candidates_of(action.action_id)
        for candidate in candidates:
            if candidate.parameter_name not in updates.parameters or not candidate.accepted:
                continue
            commit = next(
                (
                    item
                    for item in commits
                    if item.action_id == action.action_id
                    and item.parameter_name == candidate.parameter_name
                    and item.status == "committed"
                ),
                None,
            )
            if commit is None:
                return (
                    f"The accepted {candidate.parameter_name} of {label} is not committed. "
                    "Commit it with qdash_commit_agent_session_update after a pass "
                    "assessment, or ask a person, before a dependent step."
                )
            if updates.apply_backend and commit.backend_status != "applied":
                if commit.backend_status == "failed":
                    return (
                        f"The backend apply of commit {commit.commit_id} failed; a dependent "
                        "step waits until a person applies it with the reviewed call."
                    )
                return (
                    f"Commit {commit.commit_id} is not applied to the backend yet "
                    f"({commit.backend_status}); apply it and wait before a dependent step."
                )
    return None


def downstream_refusal(
    *,
    session: AgentSessionRecord,
    actions: list[AgentActionRecord],
    task_name: str,
    qid: str,
    candidates_of: CandidatesOf,
    evaluations_of: EvaluationsOf,
) -> str | None:
    """Why an autonomous step of ``task_name`` on ``qid`` must not start now, or None.

    The step waits for a backend apply of the session in flight, stops on unresolved evidence
    anywhere in the session (whatever task the step repeats), and waits for the committed
    and applied update of the other granted tasks it depends on.
    """
    commits = commit_repo.list_commits(session.project_id, session.session_id)
    in_flight = [
        commit.commit_id
        for commit in commits
        if commit.backend_status in IN_FLIGHT_BACKEND_STATUSES
    ]
    if in_flight:
        return (
            f"The backend apply of commit {', '.join(in_flight)} is still in progress; wait "
            "for it (qdash_wait_agent_candidate_apply) before the next step"
        )
    review = review_evidence(
        session=session,
        actions=actions,
        candidates_of=candidates_of,
        evaluations_of=evaluations_of,
    )
    if review.refusal is not None:
        return review.refusal
    return dependency_refusal(
        session=session,
        actions=actions,
        task_name=task_name,
        qid=qid,
        candidates_of=candidates_of,
        resolved=review.resolved,
        commits=commits,
    )


def paused_session_overlap(
    project_id: str, chip_id: str, username: str, qids: list[str]
) -> AgentSessionRecord | None:
    """The creator's own session on the chip that is paused for a person and covers a qid."""
    from qdash.api.services.calibration_session.agent_gate import load_agent_session
    from qdash.datamodel.agent_session import AgentSessionStatus

    paused = session_repo.list_covering(
        project_id,
        chip_id,
        username,
        qids,
        status=AgentSessionStatus.WAITING_FOR_HUMAN.value,
    )
    for doc in paused:
        # Loading applies the expiry, so an expired pause does not block.
        current = load_agent_session(project_id, doc.session_id)
        if current.status == AgentSessionStatus.WAITING_FOR_HUMAN:
            return current
    return None
