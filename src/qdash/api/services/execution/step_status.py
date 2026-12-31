"""What one step of a run did, from its Execution and the task results recorded in it.

Run progress and the planned workflow both read a step here, so they never disagree. A
segment's Execution runs several steps at once, so its status says nothing about any single
one of them: only the step's own tasks do.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING

from qdash.api.schemas.execution import StepTaskCounts
from qdash.datamodel.execution import ExecutionStatusModel

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.repository.execution_history import ExecutionHistoryRecord
    from qdash.repository.task_result_history import TaskProgressRow

OPEN_STEP_STATUSES = frozenset(
    {
        ExecutionStatusModel.RUNNING.value,
        ExecutionStatusModel.SCHEDULED.value,
        ExecutionStatusModel.CANCELLING.value,
    }
)
FINISHED_TASK_STATUSES = frozenset({"completed", "failed", "cancelled", "skipped"})
"""Task statuses after which the task does nothing more."""

# Note key of an Execution in which the workflow engine ran consecutive steps together.
_SEGMENT_NOTE_KEY = "segment"
_LEGACY_SEGMENT_NOTE_KEY = "v2_segment"
"""The note key segment Executions recorded before ``segment``: still read, never written."""


def segment_step_keys(doc: ExecutionHistoryRecord) -> list[str] | None:
    """The keys of the steps a segment Execution ran, or None for a one-step Execution.

    The first of ``segment`` and the legacy ``v2_segment`` that holds a segment (a mapping
    with a list of ``step_keys``) is read: another value under ``segment`` (a lab's own
    note, say) never hides a legacy segment.
    """
    note = doc.note or {}
    for name in (_SEGMENT_NOTE_KEY, _LEGACY_SEGMENT_NOTE_KEY):
        segment = note.get(name)
        keys = segment.get("step_keys") if isinstance(segment, Mapping) else None
        if isinstance(keys, list):
            return [key for key in keys if isinstance(key, str)]
    return None


def latest_attempts(rows: Iterable[TaskProgressRow]) -> list[TaskProgressRow]:
    """The last of ``rows``, oldest first, for each call on each target.

    A call retried on a target counts once, with its latest outcome. A result without a target
    (a MUX-level or setup task) is never merged with another, which may be another MUX's.
    """
    latest: dict[tuple[str, str], TaskProgressRow] = {}
    for row in rows:
        key = (row.call_id or row.name, row.qid) if row.qid else ("", row.task_id)
        latest[key] = row
    return list(latest.values())


def task_counts(tasks: Sequence[TaskProgressRow]) -> StepTaskCounts:
    """How many of a step's tasks are in each status."""
    by_status = Counter(task.status for task in tasks)
    return StepTaskCounts(
        task_total=len(tasks),
        task_completed=by_status["completed"],
        task_failed=by_status["failed"],
        task_running=by_status["running"],
        task_skipped=by_status["skipped"],
        task_cancelled=by_status["cancelled"],
    )


def _ended_step_status(execution_status: str, tasks: Sequence[TaskProgressRow]) -> str:
    """What ``tasks`` say of their step once the Execution that ran them ended.

    A task the Execution left open has no outcome, so its step never reads as completed: it
    was cancelled with the Execution, or else counts as failed.
    """
    statuses = {task.status for task in tasks}
    if "failed" in statuses:
        return ExecutionStatusModel.FAILED.value
    if not statuses <= FINISHED_TASK_STATUSES:
        if execution_status == ExecutionStatusModel.CANCELLED.value:
            return execution_status
        return ExecutionStatusModel.FAILED.value
    if "cancelled" in statuses:
        return ExecutionStatusModel.CANCELLED.value
    if statuses <= {"skipped"}:
        return "skipped"
    return ExecutionStatusModel.COMPLETED.value


def segment_step_status(execution_status: str, tasks: Sequence[TaskProgressRow]) -> str:
    """One step's status within the segment Execution that runs it with others.

    A step of an open segment is never reported as ended, even when every task recorded so
    far has: a target may still arrive from the step before. Once the segment ended, the
    step's own tasks decide, whatever its other steps did to the segment's status.
    """
    if execution_status in OPEN_STEP_STATUSES:
        if not tasks:
            return "pending"
        if execution_status == ExecutionStatusModel.CANCELLING.value:
            return execution_status
        return ExecutionStatusModel.RUNNING.value
    return _ended_step_status(execution_status, tasks)


def lone_step_status(execution_status: str, tasks: Sequence[TaskProgressRow]) -> str:
    """The status of a step with an Execution of its own, which can fail without a failed task.

    A scheduled Execution has not started its step. Without a task, as for every transform,
    the Execution's status is the step's. With tasks, one that completed says only that it
    ended: its tasks decide, as in a segment. One that failed or was cancelled did not
    complete its step, whatever its tasks say.
    """
    if execution_status == ExecutionStatusModel.SCHEDULED.value:
        return "pending"
    if not tasks or execution_status in OPEN_STEP_STATUSES:
        return execution_status
    status = _ended_step_status(execution_status, tasks)
    if execution_status == ExecutionStatusModel.COMPLETED.value:
        return status
    return status if status == ExecutionStatusModel.FAILED.value else execution_status
