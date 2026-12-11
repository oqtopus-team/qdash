"""The per-backend calibration task loader.

The task contract (``BaseTask`` and its result types) lives in ``qdash.plugin_sdk``.

Importing this package registers no task; ``ensure_backend_tasks_loaded`` registers the
built-in and custom tasks of one backend, so only the backends a process runs are imported.
"""

from qdash.workflow.calibtasks.active_protocols import generate_task_instances
from qdash.workflow.calibtasks.extensions import load_custom_tasks
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded, inherit_backend_tasks

__all__ = [
    "ensure_backend_tasks_loaded",
    "generate_task_instances",
    "inherit_backend_tasks",
    "load_custom_tasks",
]
