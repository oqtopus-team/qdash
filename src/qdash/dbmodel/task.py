import logging
from typing import Annotated, Any, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.task import TaskModel
from qdash.dbmodel.lookups import user_id_for_username
from qdash.dbmodel.odm import Document

logger = logging.getLogger(__name__)


class TaskDocument(Document):
    """Document model for a task in the database.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        name (str): The name of the task. e.g. "CheckT1" ,"CheckT2Echo" ".
        description (str): Detailed description of the task.
        task_type (str): The type of the task. e.g. "global", "qubit", "coupling".

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    name: Annotated[str, Field(description="The name of the task")]
    backend: str | None = Field(None, description="The backend of the task")
    description: Annotated[str, Field(description="Detailed description of the task")]
    task_type: Annotated[str, Field(description="The type of the task")]
    input_parameters: dict[str, Any] | None = Field(None, description="The input parameters")
    output_parameters: dict[str, Any] | None = Field(None, description="The output parameters")

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Database settings for ParameterDocument."""

        name = "task"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("name", ASCENDING), ("username", ASCENDING)],
                unique=True,
            ),
            IndexModel([("project_id", ASCENDING), ("user_id", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("username", ASCENDING)]),
        ]

    @classmethod
    def from_task_model(cls, model: TaskModel) -> "TaskDocument":
        """Create a ParameterDocument from a ParameterModel.

        Parameters
        ----------
        model : ParameterModel
            The parameter model to convert.

        Returns
        -------
        ParameterDocument
            The converted parameter document.

        """
        return cls(
            project_id=model.project_id,
            user_id=user_id_for_username(model.username),
            username=model.username,
            name=model.name,
            backend=model.backend,
            task_type=model.task_type,
            description=model.description,
            input_parameters=model.input_parameters,
            output_parameters=model.output_parameters,
        )

    @classmethod
    def insert_tasks(cls, tasks: list[TaskModel]) -> list["TaskDocument"]:
        inserted_documents = []
        for task in tasks:
            logger.debug("Inserting task: %s", task)
            doc = cast(
                "TaskDocument | None",
                cls.find_one(
                    {"project_id": task.project_id, "name": task.name, "username": task.username}
                ).run(),
            )
            if doc is None:
                logger.debug("Task %s not found. Inserting new task.", task.name)
                doc = cls.from_task_model(task)
                doc.save()
                logger.debug("Task %s inserted.", task.name)
            else:
                logger.debug("Task %s found. Updating task.", task.name)
                doc.project_id = task.project_id
                doc.user_id = user_id_for_username(task.username)
                doc.username = task.username
                doc.backend = task.backend
                doc.task_type = task.task_type
                doc.description = task.description
                doc.input_parameters = task.input_parameters
                doc.output_parameters = task.output_parameters
                doc.save()
                logger.debug("Task %s updated with new values.", task.name)
            inserted_documents.append(doc)
        return inserted_documents
