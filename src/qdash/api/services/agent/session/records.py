"""Reads of a session's action records and their authoritative results.

``evaluations_of`` is read through this module at call time (``records.evaluations_of``),
so the autonomous checks and candidate commits all see the same reader.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from qdash.api.services.calibration_session.agent_gate import (
    action_repo,
    evidence_repo,
    given,
    refresh_action_execution,
)

if TYPE_CHECKING:
    from qdash.repository.agent_session import AgentActionRecord
    from qdash.repository.evaluation import TaskEvaluationRecord

# Most sessions one list request reads before filtering by settled status.
LIST_SESSIONS_SCAN_LIMIT = 200
# Run statuses after which a measurement no longer runs.
FINISHED_RUN_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "canceled", "crashed", "skipped"}
)

__all__ = [
    "FINISHED_RUN_STATUSES",
    "LIST_SESSIONS_SCAN_LIMIT",
    "evaluations_of",
    "get_action_document",
    "refresh_action_execution",
    "session_run_tasks",
]


def get_action_document(project_id: str, session_id: str, action_id: str) -> AgentActionRecord:
    """One action of the session; 404 when it does not exist."""
    doc = action_repo.find(project_id, session_id, action_id)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent action '{action_id}' not found",
        )
    return doc


def session_run_tasks(project_id: str, session_id: str) -> list[AgentActionRecord]:
    """The session's authorized run_task actions, oldest first, with fresh run status."""
    docs = action_repo.list_authorized_run_tasks(project_id, session_id)
    return [refresh_action_execution(doc) for doc in docs]


def evaluations_of(action: AgentActionRecord) -> list[TaskEvaluationRecord]:
    """The evaluations of an action's authoritative task result; empty when none exist."""
    if action.execution_id is None or not given(action.task_name) or len(action.qids) != 1:
        return []
    task_result = evidence_repo.latest_task_result(
        action.project_id, action.execution_id, action.task_name, action.qids[0]
    )
    if task_result is None:
        return []
    return evidence_repo.list_evaluations_of_task(action.project_id, task_result.task_id)
