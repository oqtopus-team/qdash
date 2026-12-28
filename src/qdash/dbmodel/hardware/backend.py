from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class BackendDocument(Document):
    """Document model for a calibration backend registered in a project.

    Attributes
    ----------
        project_id (str): The owning project identifier (required).
        user_id (str | None): The creator's user ID.
        username (str): The creator's username snapshot.
        name (str): The backend name, e.g. "qubex".
        system_info (SystemInfoModel): Creation and update timestamps.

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
        """Database settings for BackendDocument."""

        name = "backend"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("name", ASCENDING), ("username", ASCENDING)],
                unique=True,
            ),
            IndexModel([("project_id", ASCENDING), ("user_id", ASCENDING)]),
            IndexModel([("project_id", ASCENDING), ("username", ASCENDING)]),
        ]
