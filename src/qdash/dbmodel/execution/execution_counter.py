from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import user_id_for_username
from qdash.dbmodel.odm import Document


class ExecutionCounterDocument(Document):
    """Document for the execution counter."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    date: str
    user_id: str | None = None
    username: str
    chip_id: str
    index: int
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="The system information"),
    ]

    class Settings:
        """Settings for the document."""

        name = "execution_counter"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("date", ASCENDING),
                    ("chip_id", ASCENDING),
                ],
                unique=True,
            )
        ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    @classmethod
    def get_next_index(
        cls,
        date: str,
        username: str,
        chip_id: str,
        project_id: str,
        user_id: str | None = None,
    ) -> int:
        """Allocate from the project-wide counter; retain legacy rows for lookup."""
        from qdash.dbmodel.execution.project_execution_counter import (
            ProjectExecutionCounterDocument,
        )

        return ProjectExecutionCounterDocument.get_next_index(
            date=date,
            username=username,
            chip_id=chip_id,
            project_id=project_id,
            user_id=user_id or user_id_for_username(username),
        )
