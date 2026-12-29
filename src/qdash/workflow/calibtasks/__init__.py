"""The per-backend calibration task loader.

The task contract (``BaseTask`` and its result types) lives in ``qdash.plugin_sdk``.

Importing this package loads no task; ``backend_tasks`` loads the plugin and custom tasks of
one backend on first use, so only the backends a process runs are imported.
"""

from typing import TYPE_CHECKING, Any

from qdash.workflow.calibtasks.instances import generate_task_instances, is_mux_task
from qdash.workflow.calibtasks.loader import backend_tasks, ensure_backend_tasks_loaded

__all__ = [
    "backend_tasks",
    "ensure_backend_tasks_loaded",
    "generate_task_instances",
    "is_mux_task",
]

_MOVED_TO_PLUGIN_SDK = frozenset({"BaseTask", "PostProcessResult", "RunResult"})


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
