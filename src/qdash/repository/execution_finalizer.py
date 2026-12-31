"""Finalize executions and their tasks by Prefect flow_run_id.

This module stays in ``qdash.repository`` on purpose. Both the API
(``qdash.api.services.execution_reconciliation`` and
``qdash.api.services.execution.cancellation``) and the workflow
(``qdash.workflow.service._internal.lifecycle``) call it, and it writes
directly to the execution history, task result history, and execution lock
collections. Moving it under ``qdash.api.services`` or
``qdash.workflow.service`` would make one of those packages import the other,
so the shared persistence layer is its home.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.common.plugins import emit_event
from qdash.common.utils.datetime import now
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.plugin_sdk import ExecutionCompletedEvent
from qdash.repository.execution_lock import MongoExecutionLockRepository

if TYPE_CHECKING:
    from collections.abc import Sequence

DEFAULT_OPEN_STATUSES: tuple[str, ...] = ("running", "scheduled", "cancelling")
OPEN_TASK_STATUSES: tuple[str, ...] = ("running", "scheduled", "pending")


def finalize_executions_by_flow_run_id(
    *,
    project_id: str,
    flow_run_id: str,
    status: str,
    message: str,
    from_statuses: Sequence[str] = DEFAULT_OPEN_STATUSES,
    close_tasks: bool = True,
    release_lock: bool = True,
    context: str = "finalize",
    logger: logging.Logger | None = None,
) -> list[str]:
    """Find executions with the given flow_run_id in note and close them.

    Each execution this call closes emits ``execution.completed`` to plugin hooks with
    ``status``, as a run that closes its own Execution does.

    Args:
        project_id: Project ID the executions belong to
        flow_run_id: Prefect flow run ID stored in ``note.flow_run_id``
        status: Terminal status to set on matched executions (and tasks, if closed)
        message: Message to record on matched executions (and tasks, if closed)
        from_statuses: Execution statuses eligible to be closed
        close_tasks: Whether to also close open TaskResultHistoryDocument rows
        release_lock: Whether to release the project's ExecutionLockDocument. Only
            released when the lock is unowned or owned by an execution from
            this flow, including an already completed first step, and never while an
            execution of the flow lists workers never seen to end
            (``note.unconfirmed_workers``): those may still drive the hardware, so the
            lock stays until an operator confirmed they ended and released it.
        context: Label used in log messages to identify the caller
        logger: Logger to use. Defaults to a module-level logger.

    Returns:
        List of execution_ids that were closed.

    """
    if logger is None:
        logger = logging.getLogger(__name__)

    end_time = now()

    executions = ExecutionHistoryDocument.find(
        {
            "project_id": project_id,
            "note.flow_run_id": flow_run_id,
        }
    ).run()

    if not executions:
        if release_lock:
            # Cron runs reserve before their first transform, which may
            # fail before any step history exists.
            MongoExecutionLockRepository().unlock(project_id, execution_id=f"flow:{flow_run_id}")
        logger.info(
            "%s: no matching executions for flow_run_id=%s",
            context,
            flow_run_id,
        )
        return []

    closed_execution_ids: list[str] = []

    for execution in executions:
        if execution.status not in from_statuses:
            continue
        execution_id = execution.execution_id
        logger.info(
            "%s: closing execution %s as %s (flow_run_id=%s)",
            context,
            execution_id,
            status,
            flow_run_id,
        )

        result = (
            ExecutionHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                    "note.flow_run_id": flow_run_id,
                    "status": {"$in": list(from_statuses)},
                }
            )
            .update_many({"$set": {"status": status, "end_at": end_time, "message": message}})
            .run()
        )
        if not result or result.modified_count == 0:
            logger.info(
                "%s: execution %s changed before finalization; leaving it untouched",
                context,
                execution_id,
            )
            continue

        if close_tasks:
            result = (
                TaskResultHistoryDocument.find(
                    {
                        "project_id": project_id,
                        "execution_id": execution_id,
                        "status": {"$in": list(OPEN_TASK_STATUSES)},
                    }
                )
                .update_many(
                    {
                        "$set": {
                            "status": status,
                            "message": message,
                            "end_at": end_time,
                        }
                    }
                )
                .run()
            )

            task_count = result.modified_count if result else 0
            logger.info(
                "%s: execution %s closed, %d task(s) updated",
                context,
                execution_id,
                task_count,
            )

        closed_execution_ids.append(execution_id)
        emit_event(
            ExecutionCompletedEvent(
                project_id=project_id,
                chip_id=execution.chip_id,
                execution_id=execution_id,
                username=execution.username,
                status=status,
            )
        )

    lock_owner_ids = [
        execution.execution_id
        for execution in executions
        if execution.execution_id in closed_execution_ids
        or execution.status in ("completed", "failed", "cancelled")
    ]
    lock_owner_ids.append(f"flow:{flow_run_id}")
    unconfirmed = {
        execution.execution_id: workers
        for execution in executions
        if (workers := execution.note.get(UNCONFIRMED_WORKERS_NOTE_KEY))
    }
    if release_lock and unconfirmed:
        logger.error(
            "%s: keeping the execution lock of project %s: flow run %s lost track of worker "
            "processes that may still drive the hardware (%s). Once each one is confirmed "
            "ended (its fence is no longer held, or its process is gone), release the lock "
            "with POST /admin/execution-locks/%s/release",
            context,
            project_id,
            flow_run_id,
            unconfirmed,
            project_id,
        )
        release_lock = False
    if release_lock and lock_owner_ids:
        try:
            released = MongoExecutionLockRepository().release_claims(
                project_id, lock_owner_ids, release_unowned=bool(closed_execution_ids)
            )
            if released:
                logger.info("Released execution resource claim(s) for project %s", project_id)
            else:
                logger.info(
                    "%s: execution lock for project %s is absent or owned by another execution",
                    context,
                    project_id,
                )
        except Exception:
            logger.warning("Failed to release execution lock", exc_info=True)

    return closed_execution_ids


def mark_executions_cancelling_by_flow_run_id(
    *,
    project_id: str,
    flow_run_id: str,
    from_statuses: Sequence[str] = ("running", "scheduled"),
    logger: logging.Logger | None = None,
) -> int:
    """Find executions with the given flow_run_id in note and mark them cancelling.

    This is a non-terminal transition: unlike finalization, it does not set
    ``end_at``, touch task statuses, or release the execution lock. A
    cancelling execution still owns its resources until Prefect's terminal
    state is reconciled.

    Args:
        project_id: Project ID the executions belong to
        flow_run_id: Prefect flow run ID stored in ``note.flow_run_id``
        from_statuses: Execution statuses eligible to be marked cancelling
        logger: Logger to use. Defaults to a module-level logger.

    Returns:
        Number of executions marked cancelling.

    """
    if logger is None:
        logger = logging.getLogger(__name__)

    executions = ExecutionHistoryDocument.find(
        {
            "project_id": project_id,
            "note.flow_run_id": flow_run_id,
        }
    ).run()

    if not executions:
        logger.info(
            "mark_cancelling: no matching executions for flow_run_id=%s",
            flow_run_id,
        )
        return 0

    marked_count = 0

    for execution in executions:
        if execution.status not in from_statuses:
            continue
        execution_id = execution.execution_id

        result = (
            ExecutionHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                    "note.flow_run_id": flow_run_id,
                    "status": {"$in": list(from_statuses)},
                }
            )
            .update_many({"$set": {"status": "cancelling"}})
            .run()
        )
        if not result or result.modified_count == 0:
            logger.info(
                "mark_cancelling: execution %s changed before marking; leaving it untouched",
                execution_id,
            )
            continue

        logger.info(
            "mark_cancelling: marked execution %s as cancelling (flow_run_id=%s)",
            execution_id,
            flow_run_id,
        )
        marked_count += 1

    return marked_count


def fail_open_executions(
    *,
    project_id: str,
    execution_ids: Sequence[str],
    open_statuses: Sequence[str],
    message: str,
) -> list[str]:
    """Fail each listed execution still in ``open_statuses``, then fail its open tasks.

    Each execution is closed with its own conditional update, so one that finished in the
    meantime is left untouched, and each one closed emits ``execution.completed`` with status
    ``failed``. Returns the IDs actually closed, sorted.
    """
    end_time = now()
    closed: list[str] = []
    for execution_id in execution_ids:
        result = (
            ExecutionHistoryDocument.find(
                {
                    "project_id": project_id,
                    "status": {"$in": list(open_statuses)},
                    "execution_id": execution_id,
                }
            )
            .update_many({"$set": {"status": "failed", "end_at": end_time, "message": message}})
            .run()
        )
        if result and result.modified_count:
            closed.append(execution_id)
    if closed:
        TaskResultHistoryDocument.find(
            {
                "project_id": project_id,
                "execution_id": {"$in": closed},
                "status": {"$in": list(OPEN_TASK_STATUSES)},
            }
        ).update_many({"$set": {"status": "failed", "end_at": end_time, "message": message}}).run()
        for execution in ExecutionHistoryDocument.find(
            {"project_id": project_id, "execution_id": {"$in": closed}}
        ).run():
            emit_event(
                ExecutionCompletedEvent(
                    project_id=project_id,
                    chip_id=execution.chip_id,
                    execution_id=execution.execution_id,
                    username=execution.username,
                    status="failed",
                )
            )
    return sorted(closed)
