"""Look up a backend's calibration tasks and build task instances.

Every lookup takes the runtime's ``project_tasks``: the classes of the tasks its project defines
(``qdash.workflow.calibtasks.user_tasks``), which are not in ``BaseTask.registry``. A project
task is found there first; every other name resolves through the installed tasks of the backend.

Reads of ``BaseTask.registry`` hold ``TASK_LOAD_LOCK``: while a project task imports,
``load_user_tasks`` replaces the registry with a temporary copy that must never be observed.
"""

from collections.abc import Mapping
from typing import Any, TypeAlias

from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks.extensions import TASK_LOAD_LOCK
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded

ProjectTaskClasses: TypeAlias = Mapping[str, type[BaseTask]]
"""The classes of the tasks one runtime's project defines, by task name."""


def find_task_class(
    task_name: str, backend: str, project_tasks: ProjectTaskClasses | None = None
) -> type[BaseTask] | None:
    """The class ``task_name`` runs with on ``backend``, or None when no task has that name."""
    if project_tasks is not None and task_name in project_tasks:
        return project_tasks[task_name]
    ensure_backend_tasks_loaded(backend)
    with TASK_LOAD_LOCK:
        return BaseTask.registry.get(backend, {}).get(task_name)


def backend_task_classes(
    backend: str, project_tasks: ProjectTaskClasses | None = None
) -> dict[str, type[BaseTask]]:
    """Every task ``backend`` runs, installed and of the project, by name."""
    ensure_backend_tasks_loaded(backend)
    with TASK_LOAD_LOCK:
        installed = dict(BaseTask.registry.get(backend, {}))
    return {**installed, **(project_tasks or {})}


def is_mux_task(
    task_name: str, backend: str, project_tasks: ProjectTaskClasses | None = None
) -> bool:
    """Check if a task is a MUX-level task.

    MUX-level tasks are executed once per MUX (for the representative qubit),
    not for every qubit. This is determined by the `is_mux_level` class attribute.

    Note: task_type remains "qubit" for frontend compatibility, but
    is_mux_level=True indicates this task runs once per MUX.

    Args:
        task_name: Name of the task
        backend: Backend name (e.g., 'qubex', 'qubex_emulator')
        project_tasks: The runtime's project task classes

    Returns:
        True if the task is a MUX-level task, False otherwise
    """
    task_class = find_task_class(task_name, backend, project_tasks)
    if task_class is None:
        return False
    return bool(getattr(task_class, "is_mux_level", False))


def generate_task_instances(
    task_names: list[str],
    task_details: dict[str, Any],
    backend: str,
    project_tasks: ProjectTaskClasses | None = None,
) -> dict[str, BaseTask]:
    """Instantiate each named task of ``backend`` with its entry in ``task_details``.

    Raises:
        ValueError: The backend has no tasks, or one of ``task_names`` is not a task of it.
    """
    ensure_backend_tasks_loaded(backend)
    with TASK_LOAD_LOCK:
        has_installed = backend in BaseTask.registry
    if not has_installed and len(project_tasks or {}) == 0:
        raise ValueError(f"No task registry exists for backend '{backend}'")

    task_instances = {}
    for task_name in task_names:
        task_class = find_task_class(task_name, backend, project_tasks)
        if task_class is None:
            raise ValueError(f"Task '{task_name}' is not registered for backend '{backend}'")
        task_instances[task_name] = task_class(task_details[task_name])
    return task_instances
