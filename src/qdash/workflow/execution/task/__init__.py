"""Task execution: one calibration task on one target or batch, from inputs to stored results.

Package map, in the order a task goes through it
------------------------------------------------
- :mod:`.context`: ``TaskRunContext``, the task state of a set of targets and the ``TaskRunner``
  that works on it
- :mod:`.runner`: ``TaskRunner``, which owns the order of the lifecycle: start, resolve inputs,
  run, postprocess, end
- :mod:`.batch`: the same lifecycle for a batch: one hardware run, then each qid on its own
- :mod:`.inputs`: resolves calibration inputs and run parameters before the measurement
- :mod:`.completion`: takes each measured qid through :mod:`.results`: accept its outputs, save
  artifacts and parameters, record history, and share a MUX result
- :mod:`.outcomes`: records each qid's terminal outcome in the state, events, and history
- :mod:`.state`: ``TaskState``, the in-memory task results and calibration data

:mod:`.events` runs the plugin hooks, :mod:`.errors` classifies failures, and :mod:`.types` holds
the shared protocols and result types.

``runner`` and ``completion`` drive ``inputs`` and ``results``, which never import them.

State transitions
-----------------
::

    SCHEDULED ──► RUNNING ──► COMPLETED
                     │
                     └──────► FAILED

Usage example
-------------
>>> from qdash.workflow.execution.task import TaskRunContext, TaskRunner, TaskState
>>> state = TaskState(task_result=task_result, calib_data=calib_data)
>>> runner = TaskRunner(
...     state=state,
...     calib_dir="/path/to/calib",
...     execution_id="exec-001",
...     task_manager_id="tm-001",
... )
>>> result = runner.execute_task(task, backend, qid="0")

Exceptions
----------
TaskExecutionError
    Raised when task execution fails unexpectedly.

R2ValidationError
    Raised when R² value is below threshold.

FidelityValidationError
    Raised when fidelity value exceeds 100%.
"""

from qdash.plugin_sdk import TaskType, TaskTypes
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.execution.task.results.result_saver import ResultSaver
from qdash.workflow.execution.task.runner import TaskRunner
from qdash.workflow.execution.task.state import TaskState
from qdash.workflow.execution.task.types import TaskExecutionError

__all__ = [
    "FidelityValidationError",
    "R2ValidationError",
    "ResultSaver",
    "TaskExecutionError",
    "TaskHistoryRecorder",
    "TaskResultProcessor",
    "TaskRunContext",
    "TaskRunner",
    "TaskState",
    "TaskType",
    "TaskTypes",
]
