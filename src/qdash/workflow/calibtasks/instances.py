"""Look up a backend's registered calibration tasks and build task instances."""

from typing import Any

from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded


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
    ensure_backend_tasks_loaded(backend)
    backend_registry = BaseTask.registry.get(backend)
    if backend_registry is None:
        return False

    task_class = backend_registry.get(task_name)
    if task_class is None:
        return False

    return bool(getattr(task_class, "is_mux_level", False))


def generate_task_instances(
    task_names: list[str],
    task_details: dict[str, Any],
    backend: str,
) -> dict[str, BaseTask]:
    """Instantiate each named task of ``backend`` with its entry in ``task_details``.

    Raises:
        ValueError: The backend registers no tasks, or one of ``task_names`` is not
            registered for it.
    """
    task_instances = {}

    ensure_backend_tasks_loaded(backend)
    backend_registry = BaseTask.registry.get(backend)
    if backend_registry is None:
        raise ValueError(f"No task registry exists for backend '{backend}'")

    for task_name in task_names:
        task_class = backend_registry.get(task_name)
        if task_class is None:
            raise ValueError(f"Task '{task_name}' is not registered for backend '{backend}'")
        task_instance = task_class(task_details[task_name])
        task_instances[task_name] = task_instance

    return task_instances
