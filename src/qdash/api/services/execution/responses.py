"""Response rows of executions and the task results recorded under them."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, TypedDict

from qdash.api.schemas.execution import (
    ExecutionAgentSessionLink,
    ExecutionResponseSummary,
    Task,
)
from qdash.api.services.calibration_session.links import NO_RELATIONS, ExecutionRelations
from qdash.api.services.reanalysis.resolution import ReanalyzabilityLookup
from qdash.common.utils.datetime import parse_elapsed_time
from qdash.repository.execution_history import LIST_NOTE_KEYS

if TYPE_CHECKING:
    from qdash.repository.execution_history import ExecutionHistoryRecord, ExecutionListRow
    from qdash.repository.task_result_history import MongoTaskResultHistoryRepository


class ExecutionMetadata(TypedDict):
    """The fields of an execution a re-execution starts from."""

    chip_id: str
    name: str
    tags: list[str]
    username: str


def execution_metadata(execution: ExecutionHistoryRecord) -> ExecutionMetadata:
    return {
        "chip_id": execution.chip_id,
        "name": execution.name,
        "tags": execution.tags,
        "username": execution.username,
    }


def execution_summary(
    execution: ExecutionHistoryRecord | ExecutionListRow,
    agent_session: ExecutionAgentSessionLink | None = None,
    relations: ExecutionRelations = NO_RELATIONS,
) -> ExecutionResponseSummary:
    """The list row of one execution, with its verified agent session link if any, and its
    calibration session and reported origin as ``resolve_execution_relations`` found them.

    The row's note keeps only ``LIST_NOTE_KEYS``: a stored note can hold megabytes of stage
    results, which only the execution detail returns.
    """
    return ExecutionResponseSummary(
        name=f"{execution.name}-{execution.execution_id}",
        execution_id=execution.execution_id,
        status=execution.status,
        message=execution.message,
        user_id=execution.user_id,
        username=execution.username,
        start_at=execution.start_at,
        end_at=execution.end_at,
        elapsed_time=parse_elapsed_time(execution.elapsed_time),
        tags=execution.tags,
        note=_list_note(execution.note),
        agent_session=agent_session,
        calibration_session=relations.calibration_session,
        reported_origin=relations.reported_origin,
    )


def _list_note(note: dict[str, Any]) -> dict[str, Any]:
    """The ``LIST_NOTE_KEYS`` of an execution note, the part a list row returns."""
    return {key: note[key] for key in LIST_NOTE_KEYS if key in note}


def _elapsed(seconds: float | None) -> timedelta | None:
    """A recorded elapsed time in seconds as a timedelta; None when absent or invalid."""
    if seconds is None or seconds < 0:
        return None
    try:
        return timedelta(seconds=seconds)
    except (ValueError, OverflowError):
        # NaN raises ValueError and an out-of-range value OverflowError.
        return None


def fetch_execution_tasks(
    task_results: MongoTaskResultHistoryRepository, project_id: str, execution_id: str
) -> list[Task]:
    """The task results recorded under one execution, oldest start first."""
    task_docs = task_results.list_by_execution(project_id=project_id, execution_id=execution_id)
    reanalyzable = ReanalyzabilityLookup()
    return [
        Task(
            user_id=doc.user_id,
            username=doc.username,
            task_id=doc.task_id,
            qid=doc.qid,
            name=doc.name,
            upstream_id=doc.upstream_id,
            status=doc.status,
            message=doc.message,
            input_parameters=doc.input_parameters,
            output_parameters=doc.output_parameters,
            output_parameter_names=doc.output_parameter_names,
            run_parameters=doc.run_parameters,
            note=doc.note,
            figure_path=doc.figure_path,
            json_figure_path=doc.json_figure_path,
            raw_data_path=doc.raw_data_path,
            start_at=doc.start_at,
            end_at=doc.end_at,
            elapsed_time=_elapsed(doc.elapsed_time),
            task_type=doc.task_type,
            invocation=doc.invocation,
            warnings=list(doc.warnings),
            reanalyzable=reanalyzable(doc.name, doc.backend),
        )
        for doc in task_docs
    ]
