import logging
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.backend import BackendModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import user_id_for_username
from qdash.dbmodel.odm import Document

logger = logging.getLogger(__name__)


class BackendDocument(Document):
    """Document model for a task in the database.

    Attributes
    ----------
        project_id (str): The owning project identifier (required).
        name (str): The name of the task. e.g. "CheckT1" ,"CheckT2Echo" ".
        description (str): Detailed description of the task.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    name: Annotated[str, Field(description="The name of backend")]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="The system information"),
    ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Database settings for ParameterDocument."""

        name = "backend"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("name", ASCENDING), ("username", ASCENDING)],
                unique=True,
            ),
            IndexModel([("project_id", ASCENDING), ("user_id", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("username", ASCENDING)]),
        ]

    @classmethod
    def from_backend_model(cls, model: BackendModel) -> "BackendDocument":
        """Create a BackendDocument from a BackendModel."""
        return cls(
            project_id=model.project_id,
            user_id=user_id_for_username(model.username),
            username=model.username,
            name=model.name,
        )

    @classmethod
    def insert_backend(cls, backend: BackendModel) -> list["BackendDocument"]:
        """Insert a backend into the database."""
        backend_doc = cls.from_backend_model(backend)
        backend_doc.save()
        return [backend_doc]
