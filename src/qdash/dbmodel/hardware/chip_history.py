from datetime import datetime, timedelta
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import local_now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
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

    @classmethod
    def get_yesterday_history(
        cls, chip_id: str, username: str, project_id: str
    ) -> "ChipHistoryDocument | None":
        """Get yesterday's history record for a chip.

        Parameters
        ----------
        chip_id : str
            The chip ID
        username : str
            The username of the user who created the chip
        project_id : str | None
            The project identifier

        Returns
        -------
        ChipHistoryDocument | None
            Yesterday's history record if it exists, None otherwise

        """
        yesterday = (local_now() - timedelta(days=1)).strftime("%Y%m%d")
        return cls.find_one(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "recorded_date": yesterday,
            }
        ).run()

    @classmethod
    def create_history(cls, chip_doc: ChipDocument) -> "ChipHistoryDocument":
        """Record today's history for ``chip_doc`` with one atomic upsert.

        The first call of the day creates the record; later calls refresh its chip
        metadata and keep the creator ``username`` instead of adding another record.
        The declared unique ``(project_id, chip_id, recorded_date)`` index is shadowed by
        ``init_odm`` (see ``_created_indexes``), so two first-of-day calls that run at the
        same instant can still each insert; executions call this once, when they finish.

        Args:
            chip_doc: The ChipDocument to create history from

        Returns:
            ChipHistoryDocument: The created or updated history record
        """
        today = local_now().strftime("%Y%m%d")
        history = cls(
            project_id=chip_doc.project_id,
            chip_id=chip_doc.chip_id,
            user_id=chip_doc.user_id,
            username=chip_doc.username,
            size=chip_doc.size,
            topology_id=chip_doc.topology_id,
            installed_at=chip_doc.installed_at,
            system_info=chip_doc.system_info,
            recorded_date=today,
        )
        return history.upsert_by(
            ("project_id", "chip_id", "recorded_date"), insert_only=("username",)
        )
