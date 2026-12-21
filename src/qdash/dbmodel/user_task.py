"""Database model for project-defined calibration tasks."""

from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class UserTaskDocument(Document):
    """A calibration task a project member registered as Python source.

    ``source`` is the text the worker imports; the metadata fields are what the API read from
    it statically at the last save, so the task catalog lists the task without importing it.
    ``revision`` starts at 1 and increases on every source change, so a worker reloads a task
    only when its source changed. A task is unique per project, backend, and name; it never
    reaches another project's runs.
    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    backend: Annotated[str, Field(description="Backend whose task registry receives the task")]
    task_name: Annotated[str, Field(description="Task name, the class's ``name`` attribute")]
    class_name: Annotated[str, Field(description="Name of the task class in the source")]
    source: Annotated[str, Field(description="Python source of the task module")]
    enabled: Annotated[
        bool, Field(default=True, description="Whether catalogs and runs of the project see it")
    ]
    revision: Annotated[
        int, Field(default=1, description="Source revision; increments on every source change")
    ]
    created_by: Annotated[str, Field(description="Username of the member who registered it")]
    created_by_user_id: Annotated[
        str | None, Field(default=None, description="User ID of the member who registered it")
    ]
    updated_by: Annotated[str, Field(description="Username of the member who last changed it")]
    task_type: Annotated[
        str | None, Field(default=None, description="Declared task_type, when it is a literal")
    ]
    description: Annotated[
        str | None, Field(default=None, description="Documentation description or docstring")
    ]
    documentation: Annotated[
        dict[str, Any] | None,
        Field(default=None, description="Declared TaskDocumentation fields, when any"),
    ]
    input_parameters: Annotated[
        dict[str, dict[str, Any]],
        Field(default_factory=dict, description="Input parameter metadata read from the source"),
    ]
    run_parameters: Annotated[
        dict[str, dict[str, Any]],
        Field(default_factory=dict, description="Run parameter metadata read from the source"),
    ]
    output_parameters: Annotated[
        list[str],
        Field(default_factory=list, description="Output parameter names read from the source"),
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="Created/updated timestamps"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Settings for the document."""

        name = "user_task"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("backend", ASCENDING), ("task_name", ASCENDING)],
                unique=True,
                name="project_backend_task_unique",
            ),
            IndexModel(
                [("project_id", ASCENDING), ("backend", ASCENDING), ("enabled", ASCENDING)],
                name="project_backend_enabled",
            ),
        ]
