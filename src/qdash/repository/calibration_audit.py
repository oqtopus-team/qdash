"""Reads of the records a calibration session's audit projects into its timeline.

The audit reads every record of one session in a fixed number of batched queries: its runs,
decisions and agent sessions, the step executions of each run, and their task results. It
also reads the task results and the decision a new decision or pipeline request cites, and
counts the session's children for the audit header. Nothing here writes.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - TypedDict fields are resolved at runtime
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from qdash.datamodel.calibration_session import CalibrationRunKind
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationPipelineRunDocument,
)
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.calibration_session_children import run_execution_clauses

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

# Task result fields the audit reads.
TASK_FIELDS = {
    "_id": 0,
    "task_id": 1,
    "name": 1,
    "status": 1,
    "qid": 1,
    "chip_id": 1,
    "execution_id": 1,
    "start_at": 1,
    "end_at": 1,
    "elapsed_time": 1,
    "output_parameters": 1,
    "run_parameters": 1,
}


class AuditExecutionNoteProjection(TypedDict, total=False):
    """The note fields of a step execution the audit reads."""

    flow_run_id: str | None
    calibration_run_id: str | None
    step_index: int | None


class AuditExecutionProjection(TypedDict):
    """A step execution as the audit projects it; every field but the id may be absent."""

    execution_id: str
    status: NotRequired[str | None]
    start_at: NotRequired[datetime | None]
    end_at: NotRequired[datetime | None]
    note: NotRequired[AuditExecutionNoteProjection | None]


class AuditTaskProjection(TypedDict):
    """A task result projected to ``TASK_FIELDS``; every field but the id may be absent."""

    task_id: str
    name: NotRequired[str | None]
    status: NotRequired[str | None]
    qid: NotRequired[str | None]
    chip_id: NotRequired[str | None]
    execution_id: NotRequired[str | None]
    start_at: NotRequired[datetime | None]
    end_at: NotRequired[datetime | None]
    elapsed_time: NotRequired[float | None]
    output_parameters: NotRequired[dict[str, Any] | None]
    run_parameters: NotRequired[dict[str, Any] | None]


class AuditChildCounts(TypedDict):
    """How many audited runs, agent sessions, and decisions one session has."""

    pipeline_runs: int
    agent_sessions: int
    decisions: int


def _scope(project_id: str, calibration_session_id: str) -> dict[str, Any]:
    return {"project_id": project_id, "calibration_session_id": calibration_session_id}


# An agent action's run is audited through its agent session.
_AUDITED_RUNS = {"run_kind": {"$ne": CalibrationRunKind.AGENT_ACTION.value}}


def list_audited_runs(
    project_id: str, calibration_session_id: str
) -> list[CalibrationPipelineRunDocument]:
    """The session's runs other than agent actions, by request time and ID."""
    return CalibrationPipelineRunDocument.find(
        {**_scope(project_id, calibration_session_id), **_AUDITED_RUNS},
        sort=[
            ("requested_at", SortDirection.ASCENDING),
            ("run_id", SortDirection.ASCENDING),
        ],
    ).run()


def list_decisions(
    project_id: str, calibration_session_id: str
) -> list[CalibrationDecisionDocument]:
    """The session's decisions, oldest first in quota order."""
    return CalibrationDecisionDocument.find(
        _scope(project_id, calibration_session_id),
        sort=[
            ("recorded_at", SortDirection.ASCENDING),
            ("quota_slot", SortDirection.ASCENDING),
        ],
    ).run()


def list_agent_sessions(project_id: str, calibration_session_id: str) -> list[AgentSessionDocument]:
    """The session's agent sessions, by creation time and ID."""
    return AgentSessionDocument.find(
        _scope(project_id, calibration_session_id),
        sort=[
            ("created_at", SortDirection.ASCENDING),
            ("session_id", SortDirection.ASCENDING),
        ],
    ).run()


def list_run_executions(
    project_id: str, chip_id: str, run_ids: Sequence[str], flow_run_ids: Sequence[str]
) -> list[AuditExecutionProjection]:
    """The step executions of these runs on the chip, in one query; none for no run."""
    if not run_ids:
        return []
    return list(
        cast(
            "Iterable[AuditExecutionProjection]",
            ExecutionHistoryDocument.get_collection().find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "$or": run_execution_clauses(run_ids, flow_run_ids),
                },
                {
                    "_id": 0,
                    "execution_id": 1,
                    "status": 1,
                    "start_at": 1,
                    "end_at": 1,
                    "note.flow_run_id": 1,
                    "note.calibration_run_id": 1,
                    "note.step_index": 1,
                },
            ),
        )
    )


def list_session_tasks(
    project_id: str, chip_id: str, *, execution_ids: Sequence[str], task_ids: Sequence[str]
) -> list[AuditTaskProjection]:
    """Task results on the chip of these executions or with these IDs, in one query.

    Ordered by start time and ID; none is read when both lists are empty.
    """
    clauses: list[dict[str, Any]] = []
    if execution_ids:
        clauses.append({"execution_id": {"$in": list(execution_ids)}})
    if task_ids:
        clauses.append({"task_id": {"$in": list(task_ids)}})
    if not clauses:
        return []
    return list(
        cast(
            "Iterable[AuditTaskProjection]",
            TaskResultHistoryDocument.get_collection().find(
                {"project_id": project_id, "chip_id": chip_id, "$or": clauses},
                TASK_FIELDS,
                sort=[("start_at", 1), ("task_id", 1)],
            ),
        )
    )


def list_project_tasks(project_id: str, task_ids: Sequence[str]) -> list[AuditTaskProjection]:
    """The project's task results with these IDs, on any chip, in one query."""
    return list(
        cast(
            "Iterable[AuditTaskProjection]",
            TaskResultHistoryDocument.get_collection().find(
                {"project_id": project_id, "task_id": {"$in": list(task_ids)}}, TASK_FIELDS
            ),
        )
    )


def find_decision(
    project_id: str, calibration_session_id: str, decision_id: str
) -> CalibrationDecisionDocument | None:
    """The session's decision with this ID, or None."""
    return CalibrationDecisionDocument.find_one(
        {**_scope(project_id, calibration_session_id), "decision_id": decision_id}
    ).run()


def count_children(project_id: str, calibration_session_id: str) -> AuditChildCounts:
    """How many audited runs, agent sessions, and decisions the session has."""
    scope = _scope(project_id, calibration_session_id)
    return {
        "pipeline_runs": CalibrationPipelineRunDocument.find({**scope, **_AUDITED_RUNS}).count(),
        "agent_sessions": AgentSessionDocument.find(scope).count(),
        "decisions": CalibrationDecisionDocument.find(scope).count(),
    }


__all__ = [
    "TASK_FIELDS",
    "AuditChildCounts",
    "AuditExecutionNoteProjection",
    "AuditExecutionProjection",
    "AuditTaskProjection",
    "count_children",
    "find_decision",
    "list_agent_sessions",
    "list_audited_runs",
    "list_decisions",
    "list_project_tasks",
    "list_run_executions",
    "list_session_tasks",
]
