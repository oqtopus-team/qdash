"""Project-defined calibration task router.

Project editors register calibration tasks as Python source. The API checks a source
statically and never imports or runs it; the workers of the project's runs import enabled
tasks next to the installed ones. Any project member can read the tasks; editors and owners
can register, change, and delete them.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from qdash.api.dependencies.aliases import UserTaskServiceDep
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.error import Detail
from qdash.api.schemas.success import SuccessResponse
from qdash.api.schemas.user_task import (
    ListUserTasksResponse,
    UserTaskCreateRequest,
    UserTaskResponse,
    UserTaskUpdateRequest,
    UserTaskValidateRequest,
    UserTaskValidateResponse,
)

router = APIRouter()

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": Detail, "description": "The project has no such task"}
}
_CONFLICT: dict[int | str, dict[str, Any]] = {
    409: {
        "model": Detail,
        "description": "The name is taken, or the task changed since it was read",
    }
}
_INVALID_SOURCE: dict[int | str, dict[str, Any]] = {
    422: {"model": Detail, "description": "The task source is invalid"}
}


@router.get(
    "",
    summary="List the project's tasks",
    operation_id="listUserTasks",
    response_model=ListUserTasksResponse,
)
def list_user_tasks(
    ctx: ProjectContextDep, service: UserTaskServiceDep, backend: str | None = None
) -> ListUserTasksResponse:
    """Return the tasks registered for the project, optionally of one backend."""
    return service.list_tasks(ctx.project_id, backend=backend)


@router.post(
    "/validate",
    summary="Check a task source without registering it",
    operation_id="validateUserTask",
    response_model=UserTaskValidateResponse,
)
def validate_user_task(
    body: UserTaskValidateRequest, _ctx: EditorProjectContextDep, service: UserTaskServiceDep
) -> UserTaskValidateResponse:
    """Parse the source, read the task it declares, and report every problem found."""
    return service.validate(body)


@router.post(
    "",
    summary="Register a task for the project",
    operation_id="createUserTask",
    response_model=UserTaskResponse,
    status_code=201,
    responses={**_CONFLICT, **_INVALID_SOURCE},
)
def create_user_task(
    body: UserTaskCreateRequest, ctx: EditorProjectContextDep, service: UserTaskServiceDep
) -> UserTaskResponse:
    """Check the source and store it as revision 1 of a new project task."""
    return service.create(ctx, body)


@router.get(
    "/{backend}/{task_name}",
    summary="Get a project task",
    operation_id="getUserTask",
    response_model=UserTaskResponse,
    responses=_NOT_FOUND,
)
def get_user_task(
    backend: str, task_name: str, ctx: ProjectContextDep, service: UserTaskServiceDep
) -> UserTaskResponse:
    """Return a task with its source, revision, and the metadata read from it."""
    return service.get(ctx.project_id, backend, task_name)


@router.patch(
    "/{backend}/{task_name}",
    summary="Update a project task",
    operation_id="updateUserTask",
    response_model=UserTaskResponse,
    responses={**_NOT_FOUND, **_CONFLICT, **_INVALID_SOURCE},
)
def update_user_task(
    backend: str,
    task_name: str,
    body: UserTaskUpdateRequest,
    ctx: EditorProjectContextDep,
    service: UserTaskServiceDep,
) -> UserTaskResponse:
    """Save new source as the next revision, enable or disable the task, or both."""
    return service.update(ctx, backend, task_name, body)


@router.delete(
    "/{backend}/{task_name}",
    summary="Delete a project task",
    operation_id="deleteUserTask",
    response_model=SuccessResponse,
    responses=_NOT_FOUND,
)
def delete_user_task(
    backend: str, task_name: str, ctx: EditorProjectContextDep, service: UserTaskServiceDep
) -> SuccessResponse:
    """Remove the task; later runs of the project no longer load it."""
    return service.delete(ctx, backend, task_name)
