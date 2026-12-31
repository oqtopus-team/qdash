"""Record each qid's terminal outcome and its task history for ``TaskRunner``.

The task runner decides when a qid completes or fails; this recorder applies that outcome to
task state, the qid's ``TaskExecutionResult``, the plugin events, and task history.
"""

from __future__ import annotations

import logging
import traceback
from typing import TYPE_CHECKING

from qdash.workflow.execution.task.types import truncate_stack_trace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.events import TaskEventEmitter
    from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
    from qdash.workflow.execution.task.state import TaskState
    from qdash.workflow.execution.task.types import TaskExecutionResult, TaskProtocol

logger = logging.getLogger(__name__)


class TaskOutcomeRecorder:
    """Mark qids completed or failed and record their runs in task history.

    ``source_task_id`` is the task a re-execution was started from; each started run
    records it at once, so the source lists the re-execution while it still runs.
    """

    def __init__(
        self,
        state: TaskState,
        history_recorder: TaskHistoryRecorder,
        events: TaskEventEmitter,
        source_task_id: str | None = None,
    ) -> None:
        self._state = state
        self.history_recorder = history_recorder
        self._events = events
        self.source_task_id = source_task_id

    def mark_completed(
        self, result: TaskExecutionResult, status_message: str, result_message: str
    ) -> None:
        """Mark one qid's task as completed and reflect it in its result."""
        self._state.update_task_status_to_completed(
            result.task_name, status_message, result.task_type, result.qid
        )
        result.task_id = self._task_id(result)
        result.success = True
        result.message = result_message
        self._events.emit_result(result, error=None)

    def complete_without_run_result(
        self, results: Iterable[TaskExecutionResult], terminal_qids: set[str]
    ) -> None:
        """Complete each qid whose run returned no result, without postprocessing it."""
        for result in results:
            self.mark_completed(result, "No run result", "Completed without run result")
            terminal_qids.add(result.qid)

    def record_failure(self, result: TaskExecutionResult, error: Exception) -> None:
        """Mark one qid's task as failed and reflect the error in its result.

        A failed task keeps no outputs: any committed before the failure are rolled
        back, restoring the calib_data values they replaced, so neither downstream
        tasks nor the execution record see them. Must be called from the ``except``
        block handling ``error`` so the active traceback is recorded.
        """
        stack_trace = traceback.format_exc()
        result.message = str(error)
        result.stack_trace = stack_trace
        result.output_parameters = {}
        # A failed result published nothing, even when its outputs reached the database
        # before the failure (``calibration_write`` still says what they did there).
        result.published = False
        self._state.clear_output_parameters(result.task_name, result.task_type, result.qid)
        self._state.update_task_status_to_failed(
            result.task_name,
            result.message,
            result.task_type,
            result.qid,
            truncate_stack_trace(stack_trace),
        )
        result.task_id = self._task_id(result)
        self._events.emit_result(result, error=result.message)

    def _task_id(self, result: TaskExecutionResult) -> str:
        """The ID of ``result``'s task record, which its status update ensured."""
        return self._state.get_task(result.task_name, result.task_type, result.qid).task_id

    def record_task_start(
        self, task: TaskProtocol, qid: str, execution_record: ExecutionRecord
    ) -> None:
        """Record the RUNNING task in history, linked to its re-execution source."""
        executed_task = self._state.get_task(task.get_name(), task.get_task_type(), qid)
        self.history_recorder.record_task_result(executed_task, execution_record.to_datamodel())
        if self.source_task_id is not None and self.source_task_id != "":
            self.history_recorder.set_source_task_id(
                project_id=execution_record.project_id,
                task_id=executed_task.task_id,
                source_task_id=self.source_task_id,
            )

    def record_task_history(
        self, task_name: str, task_type: str, qid: str, execution_record: ExecutionRecord
    ) -> None:
        """Record the task's current state in history."""
        self.history_recorder.record_task_result(
            self._state.get_task(task_name, task_type, qid),
            execution_record.to_datamodel(),
        )

    def end_and_record(
        self,
        task_name: str,
        task_type: str,
        qids: Sequence[str],
        execution_record: ExecutionRecord | None,
        update_execution: Callable[[ExecutionRecord], ExecutionRecord],
        results: Mapping[str, TaskExecutionResult] | None = None,
    ) -> tuple[ExecutionRecord | None, list[Exception]]:
        """End each qid's run, record its history, and update the execution once.

        A storage error never skips the remaining qids or the execution update: every
        step is attempted, and the errors are returned for the caller to raise. A qid whose
        history could not be recorded no longer counts as a success in ``results``: what
        it published may stand in the database, but its outcome was not persisted.
        """
        errors: list[Exception] = []
        for qid in qids:
            try:
                self._state.end_task(task_name, task_type, qid)
                if execution_record is not None:
                    self.record_task_history(task_name, task_type, qid, execution_record)
            except Exception as error:
                logger.exception("Failed to record %s history for qid=%s", task_name, qid)
                errors.append(error)
                result = results.get(qid) if results is not None else None
                if result is not None:
                    result.success = False
                    result.published = False
                    result.output_parameters = {}
                    result.message = f"{task_name} history was not recorded: {error}"
        if execution_record is not None:
            try:
                # Chip history is snapshotted once per execution by finish_calibration,
                # not per task: every task would rewrite the same daily document.
                execution_record = update_execution(execution_record)
            except Exception as error:
                logger.exception("Failed to update the execution after %s", task_name)
                errors.append(error)
        return execution_record, errors
