"""Finalize an execution's leftover tasks before its terminal status is recorded.

Dask workers may still be writing a task's final status when an execution ends, so
each finalization retries with progressive backoff until no task is left to mark.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.repository import MongoTaskResultHistoryRepository
    from qdash.workflow.engine.execution.service import ExecutionService

# Progressive backoff (seconds) between passes that finalize tasks Dask workers
# may still be writing.
FINALIZE_RETRY_DELAYS = (0.5, 1, 2, 3, 5)


def finalize_stale_running_tasks(
    execution_service: ExecutionService | None,
    execution_id: str | None,
    logger: Any,
    message: str = "Task was still running when execution completed",
) -> None:
    """Finalize any tasks still in RUNNING status for this execution.

    During Dask parallel execution, tasks may remain in RUNNING status if:
    - The MongoDB write for final status fails
    - Prefect task timeout prevents the finally block from completing
    - A Dask worker process crashes
    - There is latency between Dask future resolution and MongoDB write completion

    Retries with progressive backoff to handle the latency case, then marks any
    remaining running tasks as FAILED before the execution status is updated.

    Args:
        execution_service: The execution whose tasks are finalized
        execution_id: The execution's id
        logger: Logger instance for output
        message: Failure message to set on stale tasks

    """
    finalize_tasks_with_retry(
        execution_service,
        execution_id,
        logger,
        lambda repo, project_id, execution_id: repo.finalize_running_tasks(
            project_id=project_id, execution_id=execution_id, message=message
        ),
        finalized="Finalized {count} stale task(s) still in RUNNING status",
        failure="Failed to finalize stale running tasks",
    )


def finalize_tasks_on_cancel(
    execution_service: ExecutionService | None,
    execution_id: str | None,
    logger: Any,
    message: str = "Execution was cancelled",
) -> None:
    """Mark non-terminal tasks as cancelled for this execution.

    Unlike :func:`finalize_stale_running_tasks`, which only targets RUNNING tasks,
    this also marks SCHEDULED and PENDING tasks as cancelled.

    Args:
        execution_service: The execution whose tasks are finalized
        execution_id: The execution's id
        logger: Logger instance for output
        message: Cancellation message to set on tasks

    """
    finalize_tasks_with_retry(
        execution_service,
        execution_id,
        logger,
        lambda repo, project_id, execution_id: repo.finalize_tasks_on_cancel(
            project_id=project_id, execution_id=execution_id, message=message
        ),
        finalized="Cancelled {count} non-terminal task(s)",
        failure="Failed to finalize tasks on cancel",
    )


def finalize_tasks_with_retry(
    execution_service: ExecutionService | None,
    execution_id: str | None,
    logger: Any,
    finalize: Callable[[MongoTaskResultHistoryRepository, str, str], int],
    *,
    finalized: str,
    failure: str,
) -> None:
    """Run a task finalization until it finds no task left to finalize.

    Dask workers may still be writing a task's final status, so each pass
    that finalizes tasks waits with progressive backoff and checks again.
    Delays start short to minimize latency in the common case, then
    increase to handle slower edge cases. Errors are logged, not raised.

    Args:
        execution_service: The execution whose tasks are finalized
        execution_id: The execution's id
        logger: Logger instance for output
        finalize: Marks this execution's matching tasks and returns their count
        finalized: Log message for a pass that finalized ``{count}`` tasks
        failure: Log message prefix when finalization raises

    """
    if execution_service is None or execution_id is None:
        return

    project_id = execution_service.project_id
    if project_id is None:
        return

    try:
        from qdash.repository import MongoTaskResultHistoryRepository

        repo = MongoTaskResultHistoryRepository()
        retry_delays = FINALIZE_RETRY_DELAYS

        for attempt, delay in enumerate(retry_delays):
            count = finalize(repo, project_id, execution_id)
            if count > 0:
                logger.warning(
                    "[attempt %s/%s] %s for execution %s",
                    attempt + 1,
                    len(retry_delays),
                    finalized.format(count=count),
                    execution_id,
                )
                if attempt < len(retry_delays) - 1:
                    # Wait before re-checking in case more tasks
                    # are still being written by Dask workers
                    time.sleep(delay)
            else:
                if attempt == 0:
                    logger.info("All tasks in terminal state for execution %s", execution_id)
                break
    except Exception as e:
        logger.warning("%s: %s", failure, e)
