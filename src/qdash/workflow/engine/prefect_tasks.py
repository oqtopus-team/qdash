"""Prefect tasks that ExecutionRunner submits: one task run for a qid, or for a batch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from prefect import get_run_logger, task

from qdash.repository.initialize import initialize_repository
from qdash.workflow.engine.task.types import TaskPersistenceError

CACHE_POLICY_NO_CACHE: Any = None
try:
    from prefect.cache_policies import NO_CACHE
except ModuleNotFoundError:
    pass
else:
    CACHE_POLICY_NO_CACHE = NO_CACHE

__all__ = [
    "CACHE_POLICY_NO_CACHE",
    "TaskPersistenceError",
    "run_task_batch",
    "run_task_for_qid",
]

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.context import TaskRunContext


initialize_repository()


def _require_execution_record(returned: ExecutionRecord | None) -> ExecutionRecord:
    """Return the task runner's ExecutionRecord, which it always returns when given one."""
    if returned is None:
        raise RuntimeError("Task runner returned no ExecutionRecord")
    return returned


@task(name="run-task-for-qid", cache_policy=CACHE_POLICY_NO_CACHE)
def run_task_for_qid(
    backend: BaseBackend,
    execution_record: ExecutionRecord,
    task_context: TaskRunContext,
    task_instance: BaseTask,
    qid: str,
) -> tuple[ExecutionRecord, TaskRunContext]:
    """Run one calibration task for ``qid`` through the TaskRunContext's task runner."""
    logger = get_run_logger()
    logger.debug("Starting task execution: session_id=%s", task_context.id)

    task_name = task_instance.get_name()

    try:
        # Execute via TaskRunContext's task runner
        returned, _result = task_context.runner.execute(
            task=task_instance,
            backend=backend,
            execution_record=execution_record,
            qid=qid,
        )
        execution_record = _require_execution_record(returned)

        # Save session state
        task_context.save()

    except Exception as e:
        logger.exception("Failed to execute %s, id: %s", task_name, task_context.id)
        raise RuntimeError(f"Task {task_name} failed: {e}") from e

    return execution_record, task_context


@task(name="run-task-batch", cache_policy=CACHE_POLICY_NO_CACHE)
def run_task_batch(
    backend: BaseBackend,
    execution_record: ExecutionRecord,
    task_context: TaskRunContext,
    task_instance: BaseTask,
    qids: list[str],
    mux_fanout: dict[str, list[str]] | None = None,
) -> tuple[ExecutionRecord, TaskRunContext]:
    """Run one calibration task once for all ``qids`` through the TaskRunContext's task runner.

    ``mux_fanout`` opts the batch into MUX-level fan-out; see
    ``TaskRunner.execute_batch``.
    """
    logger = get_run_logger()
    logger.debug("Starting batch task execution: session_id=%s", task_context.id)

    task_name = task_instance.get_name()

    try:
        # Execute once via its batch runner so the backend can build one hardware-aware
        # experiment for the whole qid group.
        returned, _results = task_context.runner.execute_batch(
            task=task_instance,
            backend=backend,
            execution_record=execution_record,
            qids=qids,
            mux_fanout=mux_fanout,
        )
        execution_record = _require_execution_record(returned)
    except TaskPersistenceError:
        # Already says the batch measured; it must reach the call runner as is.
        raise
    except Exception as e:
        logger.exception("Failed to execute %s, id: %s", task_name, task_context.id)
        raise RuntimeError(f"Task {task_name} failed: {e}") from e

    try:
        task_context.save()
    except Exception as e:
        logger.exception(
            "Failed to save %s after its measurement, id: %s", task_name, task_context.id
        )
        msg = f"Task {task_name} measured {qids} but saving its results failed: {e}"
        raise TaskPersistenceError(msg) from e

    return execution_record, task_context
