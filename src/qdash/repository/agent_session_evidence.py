"""Reads of the executions, task results, and evaluations an agent session's actions name.

An action names its run by a Prefect operation ID (and, once resolved, a QDash execution ID).
The session services read the execution, its task result, and the evaluations of that result
through this module; the batched reads cover every action of one session in one query each,
so the audit and the graph never read per action.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.dbmodel.execution.evaluation import EvaluationDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Sequence


class MongoAgentSessionEvidenceRepository:
    """Read the records an agent session's measurements produced."""

    # --- one action -----------------------------------------------------------------------

    def find_execution_of_operation(
        self, project_id: str, operation_id: str
    ) -> ExecutionHistoryDocument | None:
        """The execution a Prefect operation created.

        Actions dispatched before ``operation_id`` held the Prefect flow run ID stored the
        QDash execution ID there instead, so both are matched.
        """
        return ExecutionHistoryDocument.find_one(
            {
                "project_id": project_id,
                "$or": [
                    {"note.flow_run_id": operation_id},
                    {"execution_id": operation_id},
                ],
            }
        ).run()

    def latest_task_result(
        self, project_id: str, execution_id: str, task_name: str, qid: str
    ) -> TaskResultHistoryDocument | None:
        """The latest-ending result of ``task_name`` on ``qid`` in the execution."""
        return TaskResultHistoryDocument.find_one(
            {
                "project_id": project_id,
                "execution_id": execution_id,
                "name": task_name,
                "qid": qid,
            },
            sort=[("end_at", SortDirection.DESCENDING)],
        ).run()

    def list_evaluations_of_task(self, project_id: str, task_id: str) -> list[EvaluationDocument]:
        """Every evaluation of one task result, oldest request first."""
        return EvaluationDocument.find(
            {"project_id": project_id, "task_id": task_id},
            sort=[("requested_at", SortDirection.ASCENDING)],
        ).run()

    # --- a session's actions --------------------------------------------------------------

    def list_executions_of_actions(
        self, project_id: str, operation_ids: Sequence[str], execution_ids: Sequence[str]
    ) -> list[ExecutionHistoryDocument]:
        """The executions the actions name, by flow run ID or by execution ID, in one query."""
        return ExecutionHistoryDocument.find(
            {
                "project_id": project_id,
                "$or": [
                    {"note.flow_run_id": {"$in": list(operation_ids)}},
                    {"execution_id": {"$in": [*operation_ids, *execution_ids]}},
                ],
            }
        ).run()

    def list_executions_on_chip(
        self, project_id: str, chip_id: str, execution_ids: Sequence[str]
    ) -> list[ExecutionHistoryDocument]:
        """The executions with these IDs that ran on ``chip_id``, in one query."""
        return ExecutionHistoryDocument.find(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "execution_id": {"$in": list(execution_ids)},
            }
        ).run()

    def list_task_results_of_executions(
        self, project_id: str, execution_ids: Sequence[str]
    ) -> list[TaskResultHistoryDocument]:
        """Every task result of these executions, earliest end first."""
        return TaskResultHistoryDocument.find(
            {"project_id": project_id, "execution_id": {"$in": list(execution_ids)}},
            sort=[("end_at", SortDirection.ASCENDING)],
        ).run()

    def list_task_results_on_chip(
        self, project_id: str, chip_id: str, execution_ids: Sequence[str]
    ) -> list[TaskResultHistoryDocument]:
        """The task results of these executions on ``chip_id``, by end time then task ID."""
        return TaskResultHistoryDocument.find(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "execution_id": {"$in": list(execution_ids)},
            },
            sort=[("end_at", SortDirection.ASCENDING), ("task_id", SortDirection.ASCENDING)],
        ).run()

    def list_evaluations_of_tasks(
        self, project_id: str, task_ids: Sequence[str]
    ) -> list[EvaluationDocument]:
        """Every evaluation of these task results, oldest request first, in one query."""
        return EvaluationDocument.find(
            {"project_id": project_id, "task_id": {"$in": list(task_ids)}},
            sort=[("requested_at", SortDirection.ASCENDING)],
        ).run()


__all__ = ["MongoAgentSessionEvidenceRepository"]
