"""Schemas for project-defined calibration task endpoints."""

from datetime import datetime

from pydantic import BaseModel, Field

from qdash.api.lib.task_catalog.user_tasks import MAX_USER_TASK_NAME_LENGTH
from qdash.api.schemas.task_file import TaskInfo
from qdash.plugin_sdk import TaskDocumentation

MAX_USER_TASK_SOURCE_LENGTH = 256 * 1024
MAX_BACKEND_NAME_LENGTH = 64

_SOURCE_DESCRIPTION = (
    "Python source of one task module (at most 256 KiB). It must declare exactly one "
    "module-level task class that subclasses BaseTask or a backend task base class."
)
_TASK_NAME_DESCRIPTION = (
    "Name the task is registered under; it must equal the class's name attribute. "
    "Omit it to use the name the source declares."
)


class UserTaskSourceProblem(BaseModel):
    """A reason a task source was rejected."""

    message: str
    line: int | None = Field(default=None, description="1-based line, when known")
    column: int | None = Field(default=None, description="1-based column, when known")


class UserTaskCreateRequest(BaseModel):
    """Body for registering a task for the project."""

    backend: str = Field(..., min_length=1, max_length=MAX_BACKEND_NAME_LENGTH)
    source: str = Field(
        ..., min_length=1, max_length=MAX_USER_TASK_SOURCE_LENGTH, description=_SOURCE_DESCRIPTION
    )
    task_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_USER_TASK_NAME_LENGTH,
        description=_TASK_NAME_DESCRIPTION,
    )
    enabled: bool = Field(default=True, description="Whether runs and catalogs see the task")


class UserTaskValidateRequest(UserTaskCreateRequest):
    """Body for checking a task source without registering it."""


class UserTaskUpdateRequest(BaseModel):
    """Body for updating a task; a new ``source`` is checked and saved as the next revision."""

    source: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_USER_TASK_SOURCE_LENGTH,
        description="New source; it must still declare the task under the same name",
    )
    enabled: bool | None = Field(default=None, description="Enable or disable the task")
    expected_revision: int | None = Field(
        default=None,
        ge=1,
        description="Reject a source change with 409 unless the task is still at this revision",
    )


class UserTaskValidateResponse(BaseModel):
    """Outcome of checking a task source."""

    ok: bool
    task: TaskInfo | None = Field(
        default=None, description="The catalog entry the source declares, when it is valid"
    )
    problems: list[UserTaskSourceProblem]


class UserTaskSummary(BaseModel):
    """A registered task in the list view (no source)."""

    task_name: str
    backend: str
    class_name: str
    enabled: bool
    revision: int
    task_type: str | None
    description: str | None
    created_by: str
    updated_by: str
    created_at: datetime
    updated_at: datetime


class UserTaskResponse(UserTaskSummary):
    """A registered task with its source and the metadata read from it."""

    source: str
    documentation: TaskDocumentation | None
    input_parameters: dict[str, dict[str, object]]
    run_parameters: dict[str, dict[str, object]]
    output_parameters: list[str]


class ListUserTasksResponse(BaseModel):
    """Tasks registered for the project."""

    tasks: list[UserTaskSummary]
    total: int
