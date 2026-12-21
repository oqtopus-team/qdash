"""The per-backend calibration task loader.

The task contract (``BaseTask`` and its result types) lives in ``qdash.plugin_sdk``.

Importing this package registers no task; ``ensure_backend_tasks_loaded`` registers the
built-in and custom tasks of one backend, so only the backends a process runs are imported.
``load_user_tasks`` registers the tasks one project stores in MongoDB.
"""

from typing import TYPE_CHECKING, Any

from qdash.workflow.calibtasks.extensions import load_custom_tasks
from qdash.workflow.calibtasks.instances import generate_task_instances, is_mux_task
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded, inherit_backend_tasks
from qdash.workflow.calibtasks.user_tasks import load_user_tasks

__all__ = [
    "ensure_backend_tasks_loaded",
    "generate_task_instances",
    "inherit_backend_tasks",
    "is_mux_task",
    "load_custom_tasks",
    "load_user_tasks",
]

_MOVED_TO_PLUGIN_SDK = frozenset({"BaseTask", "PostProcessResult", "PreProcessResult", "RunResult"})


if not TYPE_CHECKING:
    # ImportError, not AttributeError: ``from package import name`` replaces an AttributeError
    # with a bare "cannot import name" message, hiding where the symbol moved.

    def __getattr__(name: str) -> Any:
        if name in _MOVED_TO_PLUGIN_SDK:
            raise ImportError(
                f"{name} moved from {__name__} to qdash.plugin_sdk in QDash 1.12.0. "
                f"Use 'from qdash.plugin_sdk import {name}' instead.",
                name=__name__,
            )
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
