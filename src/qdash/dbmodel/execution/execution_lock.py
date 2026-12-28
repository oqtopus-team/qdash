from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ExecutionLockClaim(BaseModel):
    """One execution's hardware-resource claim."""

    execution_id: str | None = None
    chip_id: str = ""
    resources: Annotated[list[str], Field(default_factory=list)]
    exclusive: bool = False
    # When the claim was first taken; claims recorded before this field existed have none.
    claimed_at: datetime | None = None


class ExecutionLockDocument(Document):
    """Document for the execution lock."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    locked: Annotated[bool, Field(default=False, description="Whether the execution is locked")]
    execution_id: Annotated[
        str | None, Field(default=None, description="Execution that currently owns the lock")
    ]
    claims: Annotated[
        list[ExecutionLockClaim],
        Field(default_factory=list, description="Concurrent hardware-resource claims"),
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="The system information"),
    ]

    class Settings:
        """Settings for the document."""

        name = "execution_lock"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING)], unique=True),
        ]

    model_config = ConfigDict(
        from_attributes=True,
    )
