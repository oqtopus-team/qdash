"""What one step of a run did, from its Execution and the task results recorded in it.

Run progress and the planned workflow both read a step here, so they never disagree. A
segment's Execution runs several steps at once, so its status says nothing about any single
one of them: only the step's own tasks do.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from qdash.api.schemas.execution import FilterResultSummary, StepTaskCounts
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.step_record import read_filter_records

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.datamodel.step_record import FilterRecord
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

# Statuses of a task that measured, or started to.
_RAN_TASK_STATUSES = frozenset({"running", "completed", "failed"})

# Statuses of a step that leave the one after it unreached.
_NEVER_ENDED_STATUSES = frozenset({"pending", "skipped", ExecutionStatusModel.CANCELLED.value})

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


def segment_boundary(doc: ExecutionHistoryRecord) -> Literal["planning", "policy"] | None:
    """Why the segment of ``doc`` was split from the one right before it, when it says so."""
    segment = (doc.note or {}).get(_SEGMENT_NOTE_KEY)
    boundary = segment.get("boundary") if isinstance(segment, Mapping) else None
    if boundary == "planning":
        return "planning"
    return "policy" if boundary == "policy" else None


def ran_after(doc: ExecutionHistoryRecord, key: str, rows: Iterable[TaskProgressRow]) -> bool:
    """Whether a step of segment Execution ``doc`` after ``key`` ran a task (one of ``rows``)
    or, for a filter, decided on a target: then the run got past ``key``, whatever became of
    the steps before it. A filter that left every target pending was never reached."""
    keys = segment_step_keys(doc) or []
    later = set(keys[keys.index(key) + 1 :]) if key in keys else set()
    if any(row.step_id in later and row.status in _RAN_TASK_STATUSES for row in rows):
        return True
    decided = read_filter_records(doc.note)
    return any(decided[k].eligible_qids or decided[k].excluded for k in later & decided.keys())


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


def filter_result(record: FilterRecord, *, limit: int | None = None) -> FilterResultSummary:
    """What a filter decided, naming at most ``limit`` of the qubits it excluded."""
    return FilterResultSummary(
        input_count=len(record.input_qids),
        eligible_count=len(record.eligible_qids),
        excluded_count=len(record.excluded),
        pending_count=len(record.pending_qids),
        excluded=record.excluded[:limit],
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


def taskless_step_status(
    execution_status: str, previous: str | None, *, kind: str, recorded: bool, passed: bool
) -> str:
    """The status of a filter or a ``Barrier``, which run no task, in the Execution they share.

    ``previous`` is the status of the step before it, ``recorded`` whether the Execution
    holds the filter's decisions, and ``passed`` whether the run got past it
    (:func:`ran_after`).
    Like any step of an open segment, neither ends before it. A barrier waits for targets to
    end, not to succeed, so a failed step before it still counts; so does one that had no
    target to run, once the run got past the barrier.
    """
    if execution_status in OPEN_STEP_STATUSES:
        if execution_status == ExecutionStatusModel.SCHEDULED.value:
            return "pending"
        return "pending" if previous == "pending" and not passed else execution_status
    ended = recorded if kind == "filter" else passed or previous not in _NEVER_ENDED_STATUSES
    return ExecutionStatusModel.COMPLETED.value if ended else "skipped"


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
