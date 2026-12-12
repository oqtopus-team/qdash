"""Calibration task contract and the per-backend task loader.

Importing this package registers no task; ``ensure_backend_tasks_loaded`` registers the
built-in and custom tasks of one backend, so only the backends a process runs are imported.
"""

from qdash.workflow.calibtasks.active_protocols import generate_task_instances
from qdash.workflow.calibtasks.base import BaseTask
from qdash.workflow.calibtasks.extensions import load_custom_tasks
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded
from qdash.workflow.calibtasks.results import PostProcessResult, PreProcessResult, RunResult

__all__ = [
    "BaseTask",
    "PostProcessResult",
    "PreProcessResult",
    "RunResult",
    "ensure_backend_tasks_loaded",
    "generate_task_instances",
    "load_custom_tasks",
]
