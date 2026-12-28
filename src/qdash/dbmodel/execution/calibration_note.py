from datetime import datetime
from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class CalibrationNoteDocument(Document):
    """Document for storing calibration notes.

    Attributes
    ----------
        project_id (str): The project ID for multi-tenancy.
        username (str): The username of the user who created the note.
        chip_id (str): The chip ID associated with this note.
        execution_id (str): The execution ID associated with this note.
        task_id (str): The task ID associated with this note.
        note (dict): The calibration note data.
        timestamp (datetime): The time when the note was last updated.
        system_info (SystemInfoModel): The system information.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    chip_id: Annotated[str, Field(description="The chip ID associated with this note")]
    execution_id: Annotated[str, Field(description="The execution ID associated with this note")]
    task_id: Annotated[str, Field(description="The task ID associated with this note")]
    note: Annotated[dict[str, Any], Field(description="The calibration note data")]
    version: Annotated[
        int, Field(default=0, description="Version number, incremented on each update")
    ]
    timestamp: Annotated[
        datetime, Field(default_factory=now, description="The time when the note was last updated")
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="The system information"),
    ]

    class Settings:
        """Settings for the document."""

        name = "calibration_note"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("execution_id", ASCENDING),
                    ("task_id", ASCENDING),
                    ("chip_id", ASCENDING),
                ],
                unique=True,
            ),
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING), ("timestamp", ASCENDING)],
                name="project_chip_timestamp_idx",
            ),
        ]

    model_config = ConfigDict(
        from_attributes=True,
    )
