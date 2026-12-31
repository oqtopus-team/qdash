"""Merging a task run into its session, and the result ExecutionRunner returns for it."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task import BaseTaskResultModel, CalibDataModel
    from qdash.workflow.execution.task.context import TaskRunContext

TaskRunResult = dict[str, Any]
"""One task run's output parameters by name, plus its ``task_id``.

Output parameter names depend on the task, so the shape stays an open ``dict``: a
``TypedDict`` would reject reading a task's outputs such as ``result["qubit_frequency"]``.
A batch run's result also carries ``status`` (``"success"``, ``"failed"`` or the
run's own status) and, when the run has one, its ``error`` (failed) or ``message``.
"""

BatchTaskRunResults = dict[str, TaskRunResult]
"""Each qid of a batch run to that run's :data:`TaskRunResult`."""


def merge_calib_data(session: CalibDataModel, executed: CalibDataModel) -> None:
    """Copy a run's calibration data into the session's.

    Merged per parameter, so a qid's values that the run did not carry, such as ones
    another call published meanwhile, are kept.
    """
    for target, source in (
        (session.qubit, executed.qubit),
        (session.coupling, executed.coupling),
    ):
        for qid, params in source.items():
            target.setdefault(qid, {}).update(params)


def extract_run_result(
    executed_context: TaskRunContext,
    executed_task: BaseTaskResultModel,
    task_name: str,
    task_type: str,
    qid: str,
) -> TaskRunResult:
    """Return the output parameters of ``executed_task`` with its ``task_id``."""
    result = executed_context.state.get_output_parameter_by_task_name(
        task_name, task_type=task_type, qid=qid
    )
    result["task_id"] = executed_task.task_id
    return dict(result)


def add_batch_status(result: TaskRunResult, executed_task: BaseTaskResultModel) -> None:
    """Add a batch run's ``status`` and its ``error`` or ``message`` to ``result``."""
    status = executed_task.status.value
    if status == "failed":
        result["status"] = "failed"
        if executed_task.message:
            result["error"] = executed_task.message
    elif status == "completed":
        result["status"] = "success"
    else:
        result["status"] = status
        if executed_task.message:
            result["message"] = executed_task.message


def attach_task_ids(exc: Exception, task_ids: Mapping[str, str]) -> None:
    """Record the failed runs' task ids on the exception for the call result."""
    # Some builtin exceptions reject attributes; the result then lacks the id.
    with contextlib.suppress(AttributeError, TypeError):
        vars(exc)["qdash_task_ids"] = dict(task_ids)
