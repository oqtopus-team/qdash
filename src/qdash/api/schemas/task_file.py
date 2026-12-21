"""Schema definitions for task file router."""

from typing import Literal

from pydantic import BaseModel, Field

from qdash.plugin_sdk import TaskDocumentation


class TaskFileBackend(BaseModel):
    """Task file backend model."""

    name: str
    path: str


class ListTaskFileBackendsResponse(BaseModel):
    """Response model for listing task file backends."""

    backends: list[TaskFileBackend]


class TaskFileSettings(BaseModel):
    """Task file settings model."""

    default_backend: str | None = None
    default_view_mode: str | None = None  # "tasks" or "files"
    sort_order: str | None = None  # "category", "type_then_name", "name_only", "file_path"


class TaskInfo(BaseModel):
    """Task information extracted from Python file."""

    name: str
    class_name: str
    task_type: str | None = None
    description: str | None = Field(
        default=None,
        description=(
            "Short task description: documentation.description when the task declares "
            "documentation, otherwise the class docstring."
        ),
    )
    documentation: TaskDocumentation | None = Field(
        default=None,
        description="Structured guidance the task class declares, when it declares any.",
    )
    file_path: str
    category: str | None = None  # From plugins.yaml categories
    enabled: bool = True  # Whether task is in enabled_tasks list
    input_parameters: dict[str, dict[str, object]] = Field(default_factory=dict)
    run_parameters: dict[str, dict[str, object]] = Field(default_factory=dict)
    output_parameters: list[str] = Field(
        default_factory=list,
        description="Names of the calibration parameters the task writes when it completes.",
    )
    origin: Literal["installed", "project"] = Field(
        default="installed",
        description=(
            "Where the task is defined: 'installed' for tasks of QDash, its plugins and task "
            "directories; 'project' for a task registered for the requesting project."
        ),
    )


class ListTaskInfoResponse(BaseModel):
    """Response model for listing task info."""

    tasks: list[TaskInfo]


class BackendDefinitionResponse(BaseModel):
    """Backend definition from configuration."""

    description: str = ""
    tasks: list[str] = []


class BackendConfigResponse(BaseModel):
    """Response model for backend configuration."""

    default_backend: str
    backends: dict[str, BackendDefinitionResponse] = {}
    categories: dict[str, list[str]] = {}
