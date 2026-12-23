"""Timeline events of a session's candidate commits and the backend applies they request."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.schemas.agent_session import AgentAuditEvent
from qdash.api.services.agent.agent_session.audit_records import event_time, snapshot_value
from qdash.api.services.audit_timeline import recorded_model, utc

if TYPE_CHECKING:
    from qdash.api.services.agent.agent_session.audit_records import SessionAuditRecords
    from qdash.repository.agent_candidate_commit import CandidateCommitRecord

FAILED_PERSISTENCE = "Candidate persistence failed"


def candidate_commit_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each single-parameter candidate commit."""
    events: list[AgentAuditEvent] = []
    for commit in records.commits:
        # A commit under session authority acts on the agent's pass decision; its model is
        # the one QDash froze from that decision. A reviewed commit is a person's.
        scoped = commit.authority == "session_policy"
        commit_model = (
            recorded_model(commit.assessment_evidence.get("assessment", {}).get("model"))
            if scoped
            else None
        )
        before = snapshot_value(commit.before_snapshot)
        after = snapshot_value(commit.after_snapshot)
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"candidate_commit:{commit.commit_id}",
                state_version=commit.state_version_before,
                at=event_time(commit.created_at),
                kind="candidate_commit",
                summary=(
                    f"Commit of {commit.parameter_name} = {commit.value} on {commit.qid}: "
                    f"{commit.status}"
                    + (f" (was {before})" if commit.status == "committed" else "")
                    + (" under the session's approved update authority" if scoped else "")
                ),
                actor=commit.committed_by,
                # A session_policy commit is the agent acting on the creator's one approval.
                actor_kind="agent" if scoped else "human",
                provenance="server_record",
                status=commit.status,
                status_is_current=True,
                action_id=commit.action_id,
                execution_id=commit.execution_id,
                task_id=commit.task_id,
                task_name=commit.task_name,
                qid=commit.qid,
                commit_id=commit.commit_id,
                model=commit_model,
                missing=(
                    []
                    if commit.status != "committed" or commit.after_snapshot is not None
                    else ["after_snapshot"]
                )
                + (["model"] if scoped and commit_model is None else []),
                data={
                    "parameter_name": commit.parameter_name,
                    "value": commit.value,
                    "before_value": before,
                    "after_value": after,
                    "reason": FAILED_PERSISTENCE if commit.status == "failed" else commit.reason,
                    "committed_at": utc(commit.committed_at),
                    "state_version_before": commit.state_version_before,
                    "state_version_after": commit.state_version_after,
                    "authority": commit.authority,
                    "decision_id": commit.decision_id,
                    "assessment_evidence": commit.assessment_evidence,
                },
            )
        )
    return events


def _backend_apply_event(commit: CandidateCommitRecord) -> AgentAuditEvent:
    return AgentAuditEvent(
        sequence=0,
        event_id=f"backend_apply:{commit.commit_id}",
        state_version=commit.state_version_after,
        at=event_time(commit.backend_requested_at),
        kind="backend_apply",
        summary=(
            f"Backend apply of {commit.parameter_name} on {commit.qid}: {commit.backend_status}"
            + (" (verified)" if commit.backend_verified else "")
        ),
        actor=None,
        actor_kind="worker",
        provenance="server_record",
        status=commit.backend_status,
        status_is_current=True,
        action_id=commit.action_id,
        task_id=commit.task_id,
        qid=commit.qid,
        commit_id=commit.commit_id,
        data={
            "operation_id": commit.backend_operation_id,
            "backend_name": commit.backend_name,
            "target_files": commit.backend_target_files,
            "changed_files": commit.backend_changed_files,
            "verified": commit.backend_verified,
            "base_git_commit": commit.backend_base_git_commit,
            "git_commit": commit.backend_git_commit,
            "push_to_github": commit.backend_push_to_github,
            "authority": commit.backend_authority,
            "requested_by": commit.backend_requested_by,
            "applied_at": utc(commit.backend_applied_at),
            "error_recorded": bool(commit.backend_error),
        },
    )


def backend_apply_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each requested apply of a committed candidate to the backend configuration."""
    return [
        _backend_apply_event(commit)
        for commit in records.commits
        if commit.backend_requested_at is not None
    ]


def candidate_set_commit_events(records: SessionAuditRecords) -> list[AgentAuditEvent]:
    """Each commit of several candidates of one qubit together."""
    events: list[AgentAuditEvent] = []
    for set_commit in records.set_commits:
        names = [str(item.get("parameter_name")) for item in set_commit.candidates]
        events.append(
            AgentAuditEvent(
                sequence=0,
                event_id=f"candidate_set_commit:{set_commit.commit_id}",
                state_version=set_commit.state_version_before,
                at=event_time(set_commit.created_at),
                kind="candidate_set_commit",
                summary=f"Commit of {', '.join(names)} on {set_commit.qid}: {set_commit.status}",
                actor=set_commit.committed_by,
                actor_kind="human",
                provenance="server_record",
                status=set_commit.status,
                status_is_current=True,
                qid=set_commit.qid,
                commit_id=set_commit.commit_id,
                data={
                    "candidates": [
                        {
                            "parameter_name": item.get("parameter_name"),
                            "value": item.get("value"),
                            "action_id": item.get("action_id"),
                            "task_id": item.get("task_id"),
                            "execution_id": item.get("execution_id"),
                            "before_value": snapshot_value(
                                set_commit.before_snapshot.get(str(item.get("parameter_name")))
                            ),
                            "after_value": snapshot_value(
                                set_commit.after_snapshot.get(str(item.get("parameter_name")))
                            ),
                        }
                        for item in set_commit.candidates
                    ],
                    "reason": (
                        FAILED_PERSISTENCE if set_commit.status == "failed" else set_commit.reason
                    ),
                    "committed_at": utc(set_commit.committed_at),
                },
            )
        )
    return events
