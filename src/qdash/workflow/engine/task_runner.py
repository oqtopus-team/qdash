from __future__ import annotations

from typing import TYPE_CHECKING, Any

from prefect import get_run_logger, task

from qdash.dbmodel.initialize import initialize

CACHE_POLICY_NO_CACHE: Any = None
try:
    from prefect.cache_policies import NO_CACHE
except ModuleNotFoundError:
    pass
else:
    CACHE_POLICY_NO_CACHE = NO_CACHE

if TYPE_CHECKING:
    from qdash.workflow.calibtasks.base import BaseTask
    from qdash.workflow.engine.backend.base import BaseBackend
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.context import TaskContext


def validate_task_name(
    task_names: list[str],
    backend: str | None = None,
) -> list[str]:
    """Validate task names against backend.yaml configuration.

    Parameters
    ----------
    task_names : list[str]
        List of task names to validate
    backend : str | None
        Backend name (e.g., 'qubex', 'fake'). If None, uses default backend.

    Returns
    -------
    list[str]
        The validated task names

    Raises
    ------
    ValueError
        If any task name is invalid for the specified backend

    """
    from qdash.common.config.backend import get_default_backend, is_task_available

    if backend is None:
        backend = get_default_backend()

    for task_name in task_names:
        if not is_task_available(task_name, backend):
            raise ValueError(
                f"Invalid task name: {task_name} (not available for backend '{backend}')"
            )
    return task_names


initialize()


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
) -> tuple[ExecutionRecord, TaskContext]:
    """Execute dynamic task for batch using ExecutionRecord and TaskContext."""
    logger = get_run_logger()
    logger.debug("Starting batch task execution: session_id=%s", task_context.id)

    task_name = task_instance.get_name()

    try:
        # Execute once via batch_run so the backend can build one hardware-aware
        # experiment for the whole qid group.
        returned, _results = task_context.executor.execute_batch(
            task=task_instance,
            backend=backend,
            execution_record=execution_record,
            qids=qids,
        )
        execution_record = _require_execution_record(returned)

        # Save session state
        task_context.save()

    except Exception as e:
        logger.exception("Failed to execute %s, id: %s", task_name, task_context.id)
        raise RuntimeError(f"Task {task_name} failed: {e}") from e

    return execution_record, task_context
