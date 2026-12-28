from __future__ import annotations

import uuid
from typing import Annotated, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ProjectDocument(Document):
    """Mongo document representing a collaborative project.

    Ownership transfers also store two fields outside this model, which reads leave out and
    saves keep: ``transfer_lock`` (``token``, ``expires_at``), held while a transfer runs,
    and ``transfer_epoch``, the count of transfers, which fences their membership writes.
    """

    project_id: Annotated[
        str, Field(default_factory=lambda: str(uuid.uuid4()), description="Project identifier")
    ]
    owner_user_id: Annotated[str, Field(description="Project owner user ID")]
    owner_username: Annotated[str, Field(description="Project owner username snapshot")]
    name: Annotated[str, Field(description="Project display name")]
    description: Annotated[str | None, Field(default=None, description="Project description")]
    tags: Annotated[list[str], Field(default_factory=list, description="Project tags")]
    default_role: Annotated[
        ProjectRole, Field(default=ProjectRole.VIEWER, description="Default role for invite links")
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="System info timestamps"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo collection metadata."""

        name = "project"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING)], unique=True),
            IndexModel([("owner_user_id", ASCENDING), ("name", ASCENDING)]),
            IndexModel([("owner_username", ASCENDING), ("name", ASCENDING)], unique=True),
        ]

    @classmethod
    def find_by_id(cls, project_id: str) -> ProjectDocument | None:
        """Helper to lookup project by id."""
        result = cls.find_one({"project_id": project_id}).run()
        return cast("ProjectDocument | None", result)
