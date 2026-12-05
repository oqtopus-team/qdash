"""Reads of a session's action records and their authoritative results.

``evaluations_of`` is read through this module at call time (``records.evaluations_of``),
so the autonomous checks and candidate commits all see the same reader.
"""

from __future__ import annotations

from typing import cast

from fastapi import HTTPException, status

from qdash.api.services.agent_session_gate import given
from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.agent_session import AgentActionDocument
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

# Most sessions one list request reads before filtering by settled status.
LIST_SESSIONS_SCAN_LIMIT = 200
# Run statuses after which a measurement no longer runs.
FINISHED_RUN_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "canceled", "crashed", "skipped"}
)


def get_action_document(project_id: str, session_id: str, action_id: str) -> AgentActionDocument:
    """One action of the session; 404 when it does not exist."""
    doc = cast(
        "AgentActionDocument | None",
        AgentActionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "action_id": action_id}
        ).run(),
    )
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent action '{action_id}' not found",
        )
    return doc


def refresh_action_execution(doc: AgentActionDocument) -> AgentActionDocument:
    """Resolve a Prefect operation to its QDash execution without changing flow IDs."""
    if doc.operation_id is None:
        return doc
    # operation_id is the Prefect flow run ID. Actions dispatched before that
    # was fixed stored the QDash execution ID there instead, so match both.
    execution = ExecutionHistoryDocument.find_one(
        {
            "project_id": doc.project_id,
            "$or": [
                {"note.flow_run_id": doc.operation_id},
                {"execution_id": doc.operation_id},
            ],
        }
    ).run()
    if execution is None:
        return doc
    if doc.execution_id != execution.execution_id or doc.execution_status != execution.status:
        doc.execution_id = execution.execution_id
        doc.execution_status = execution.status
        # A targeted update, so it never overwrites a concurrent dispatch reservation.
        AgentActionDocument.get_motor_collection().update_one(
            {"action_id": doc.action_id},
            {
                "$set": {
                    "execution_id": execution.execution_id,
                    "execution_status": execution.status,
                }
            },
        )
    return doc


def session_run_tasks(project_id: str, session_id: str) -> list[AgentActionDocument]:
    """The session's authorized run_task actions, oldest first, with fresh run status."""
    docs = cast(
        "list[AgentActionDocument]",
        AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_type": AgentActionType.RUN_TASK.value,
                "decision": AgentActionDecision.AUTHORIZED.value,
            },
            sort=[("created_at", SortDirection.ASCENDING)],
        ).run(),
    )
    return [refresh_action_execution(doc) for doc in docs]


def evaluations_of(action: AgentActionDocument) -> list[EvaluationDocument]:
    """The evaluations of an action's authoritative task result; empty when none exist."""
    if action.execution_id is None or not given(action.task_name) or len(action.qids) != 1:
        return []
    task_result = TaskResultHistoryDocument.find_one(
        {
            "project_id": action.project_id,
            "execution_id": action.execution_id,
            "name": action.task_name,
            "qid": action.qids[0],
        },
        sort=[("end_at", SortDirection.DESCENDING)],
    ).run()
    if task_result is None:
        return []
    return cast(
        "list[EvaluationDocument]",
        EvaluationDocument.find(
            {"project_id": action.project_id, "task_id": task_result.task_id},
            sort=[("requested_at", SortDirection.ASCENDING)],
        ).run(),
    )
