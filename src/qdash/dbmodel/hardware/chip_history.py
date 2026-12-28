from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import local_now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ChipHistoryDocument(Document):
    """Data model for chip history.

    Qubit and coupling history data are stored in separate QubitHistoryDocument
    and CouplingHistoryDocument collections for scalability (256+ qubits).

    Attributes
    ----------
        project_id (str): The owning project identifier.
        chip_id (str): The chip ID. e.g. "chip1".
        size (int): The size of the chip.
        installed_at (datetime): The time when the chip was installed.
        system_info (SystemInfo): The system information.
        recorded_date (str): The date when this history record was created (YYYYMMDD).

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    size: Annotated[int, Field(description="The size of the chip")]
    topology_id: str | None = Field(None, description="Topology template ID")
    installed_at: Annotated[datetime, Field(description="The time when the chip was installed")]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]
    recorded_date: Annotated[
        str,
        Field(
            default_factory=lambda: local_now().strftime("%Y%m%d"),
            description="The date when this history record was created",
        ),
    ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "chip_history"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("recorded_date", ASCENDING),
                ],
                unique=True,
            ),
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING), ("recorded_date", DESCENDING)]
            ),
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING), ("recorded_date", DESCENDING)]
            ),
        ]
