"""Task file router for QDash API."""

from __future__ import annotations

import logging

from fastapi import APIRouter

from qdash.api.dependencies.aliases import TaskFileServiceDep, UserTaskServiceDep
from qdash.api.lib.project import OptionalProjectContextDep
from qdash.api.schemas.task_file import (
    BackendConfigResponse,
    ListTaskFileBackendsResponse,
    ListTaskInfoResponse,
    TaskFileSettings,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/task-files/settings",
    response_model=TaskFileSettings,
    summary="Get task file settings",
    operation_id="getTaskFileSettings",
)
def get_task_file_settings(
    service: TaskFileServiceDep,
) -> TaskFileSettings:
    """Get task file settings from config/app/settings.yaml.

    Returns
    -------
        Task file settings including default backend

    """
    return service.get_settings()


@router.get(
    "/task-files/backends",
    response_model=ListTaskFileBackendsResponse,
    summary="List available task file backends",
    operation_id="listTaskFileBackends",
)
def list_task_file_backends(
    service: TaskFileServiceDep,
) -> ListTaskFileBackendsResponse:
    """List all available backend directories in calibtasks.

    Returns
    -------
        List of backend names and paths

    """
    return service.list_backends()


@router.get(
    "/task-files/backend-config",
    response_model=BackendConfigResponse,
    summary="Get backend configuration",
    operation_id="getBackendConfig",
)
def get_backend_config(
    service: TaskFileServiceDep,
) -> BackendConfigResponse:
    """Get backend configuration from config/app/plugins.yaml.

    Returns
    -------
        Backend configuration

    """
    return service.get_backend_config()


@router.get(
    "/task-files/tasks",
    response_model=ListTaskInfoResponse,
    summary="List all tasks in a backend",
    operation_id="listTaskInfo",
)
def list_task_info(
    backend: str,
    service: TaskFileServiceDep,
    user_tasks: UserTaskServiceDep,
    ctx: OptionalProjectContextDep,
    sort_order: str | None = None,
    enabled_only: bool = False,
) -> ListTaskInfoResponse:
    """List all task definitions found in a backend directory.

    With an ``X-Project-Id`` header, the enabled tasks registered for that project follow
    the installed tasks, with ``origin`` set to ``project``.

    Args:
    ----
        backend: Backend name (e.g., "qubex", "qubex_emulator")
        sort_order: Sort order for tasks
        enabled_only: If True, only return tasks that are enabled

    Returns:
    -------
        List of task information

    """
    installed = service.list_task_info(backend, sort_order=sort_order, enabled_only=enabled_only)
    if ctx is None:
        return installed
    return user_tasks.with_project_tasks(ctx.project_id, backend, installed)
