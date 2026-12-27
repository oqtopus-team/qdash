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
    "execute_dynamic_task_batch_service",
    "execute_dynamic_task_by_qid_service",
]

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseBackend, BaseTask
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.context import TaskContext


initialize_repository()


def _require_execution_record(returned: ExecutionRecord | None) -> ExecutionRecord:
    """Return the executor's ExecutionRecord, which it always returns when given one."""
    if returned is None:
        raise RuntimeError("Executor returned no ExecutionRecord")
    return returned


@task(name="execute-dynamic-task-service", cache_policy=CACHE_POLICY_NO_CACHE)
def execute_dynamic_task_by_qid_service(
    backend: BaseBackend,
    execution_record: ExecutionRecord,
    task_context: TaskContext,
    task_instance: BaseTask,
    qid: str,
) -> tuple[ExecutionRecord, TaskContext]:
    """Execute dynamic task using ExecutionRecord and TaskContext.

    This is the new implementation using the simplified architecture.
    """
    logger = get_run_logger()
    logger.debug("Starting task execution: session_id=%s", task_context.id)

    task_name = task_instance.get_name()

    try:
        # Execute via TaskContext's executor
        returned, _result = task_context.executor.execute(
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


@task(name="execute-dynamic-task-batch-service", cache_policy=CACHE_POLICY_NO_CACHE)
def execute_dynamic_task_batch_service(
    backend: BaseBackend,
    execution_record: ExecutionRecord,
    task_context: TaskContext,
    task_instance: BaseTask,
    qids: list[str],
    mux_fanout: dict[str, list[str]] | None = None,
) -> tuple[ExecutionRecord, TaskContext]:
    """Execute dynamic task for batch using ExecutionRecord and TaskContext.

    ``mux_fanout`` opts the batch into MUX-level fan-out; see
    ``TaskExecutor.execute_batch``.
    """
    logger = get_run_logger()
    logger.debug("Starting batch task execution: session_id=%s", task_context.id)

    task_name = task_instance.get_name()

    try:
        # Execute once via its batch runner so the backend can build one hardware-aware
        # experiment for the whole qid group.
        returned, _results = task_context.executor.execute_batch(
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
