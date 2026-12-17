"""Plugin before-hook checks and task outcome events for TaskExecutor."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qdash.common.plugins import emit_event, require_allowed
from qdash.plugin_sdk import (
    BeforeTaskEvent,
    InterceptDecision,
    TaskCompletedEvent,
    TaskFailedEvent,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.types import TaskExecutionResult

logger = logging.getLogger(__name__)


class TaskEventEmitter:
    """Describe the run in progress to plugin hooks and emit its task events.

    The executor sets the scope at the start of each run so the before-hook check and
    the outcome events name the run's project, chip, and backend. Both are fail-open:
    a run that cannot describe itself logs a warning and the task proceeds unchanged.
    """

    def __init__(self, execution_id: str) -> None:
        self._execution_id = execution_id
        self._backend: BaseBackend | None = None
        self._record: ExecutionRecord | None = None

    def set_scope(self, backend: BaseBackend, execution_record: ExecutionRecord | None) -> None:
        """Remember the run whose task events are emitted."""
        self._backend = backend
        self._record = execution_record

    def scope(self) -> tuple[str | None, str | None, str]:
        """Return the project, chip, and backend of the run in progress."""
        record = self._record
        chip_id = record.chip_id if record is not None else None
        project_id = record.state_manager.project_id if record is not None else None
        backend = self._backend.name if self._backend is not None else ""
        return project_id, chip_id, backend

    def require_task_allowed(self, task_name: str, qid: str) -> InterceptDecision:
        """Ask the plugin before-hooks whether the task may run for ``qid``.

        Returns the allowing decision, whose ``overrides`` the caller applies to the task.
        A run whose backend or record cannot describe itself logs a warning and runs the
        task without asking or overrides.

        Raises:
            PluginInterceptionError: A before-hook stopped the task; the caller records it
                as the task's failure.
        """
        try:
            project_id, chip_id, backend = self.scope()
        except Exception as e:
            logger.warning("Cannot describe task %s for plugin before-hooks: %s", task_name, e)
            return InterceptDecision(allow=True)
        return require_allowed(
            BeforeTaskEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self._execution_id,
                task_name=task_name,
                qid=qid,
                backend=backend,
            )
        )

    def emit_outcome(self, task_name: str, qid: str, *, error: str | None) -> None:
        """Emit ``task.completed``, or ``task.failed`` with ``error``, to plugin hooks."""
        try:
            project_id, chip_id, backend = self.scope()
        except Exception as e:
            logger.warning("Cannot describe task %s for plugin hooks: %s", task_name, e)
            return
        if error is None:
            event: TaskCompletedEvent | TaskFailedEvent = TaskCompletedEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self._execution_id,
                task_name=task_name,
                qid=qid,
                backend=backend,
                status="completed",
            )
        else:
            event = TaskFailedEvent(
                project_id=project_id,
                chip_id=chip_id,
                execution_id=self._execution_id,
                task_name=task_name,
                qid=qid,
                backend=backend,
                error=error,
            )
        emit_event(event)

    def emit_result(self, result: TaskExecutionResult, *, error: str | None) -> None:
        """Emit the outcome event of one qid's execution result."""
        self.emit_outcome(result.task_name, result.qid, error=error)

    def emit_distributed(self, task_name: str, task_type: str, qid: str, error: str | None) -> None:
        """Emit the event of a qid that a MUX-level task's result was fanned out to.

        Matches ``MuxDistributor``'s ``on_outcome`` callback; the task type is not part
        of the event.
        """
        del task_type
        self.emit_outcome(task_name, qid, error=error)
