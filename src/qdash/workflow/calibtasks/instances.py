"""Look up a backend's calibration tasks and build task instances."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.calibtasks.loader import backend_tasks

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask


def is_mux_task(task_name: str, backend: str) -> bool:
    """Check if a task is a MUX-level task.

    MUX-level tasks are executed once per MUX (for the representative qubit),
    not for every qubit. This is determined by the `is_mux_level` class attribute.

    Note: task_type remains "qubit" for frontend compatibility, but
    is_mux_level=True indicates this task runs once per MUX.

    Args:
        task_name: Name of the task
        backend: Backend name (e.g., 'qubex', 'qubex_emulator')

    Returns:
        True if the task is a MUX-level task, False otherwise
    """
    task_class = backend_tasks(backend).get(task_name)
    return task_class is not None and bool(task_class.is_mux_level)


def generate_task_instances(
    task_names: list[str],
    task_details: dict[str, Any],
    backend: str,
) -> dict[str, BaseTask]:
    """Instantiate each named task of ``backend`` with its entry in ``task_details``.

    Raises:
        ValueError: The backend has no tasks, or one of ``task_names`` is not one of them.
    """
    task_instances = {}

    task_classes = backend_tasks(backend)
    if not task_classes:
        raise ValueError(f"No task registry exists for backend '{backend}'")

    for task_name in task_names:
        task_class = task_classes.get(task_name)
        if task_class is None:
            raise ValueError(f"Task '{task_name}' is not registered for backend '{backend}'")
        task_instance = task_class(task_details[task_name])
        task_instances[task_name] = task_instance

    return task_instances
