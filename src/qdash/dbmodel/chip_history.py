import logging
from datetime import datetime, timedelta
from typing import Annotated, ClassVar, cast

from bunnet import Document
from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import local_now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.chip import ChipDocument

logger = logging.getLogger(__name__)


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
        return cast(
            "ChipHistoryDocument | None",
            cls.find_one(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "recorded_date": yesterday,
                }
            ).run(),
        )

    @classmethod
    def create_history(cls, chip_doc: ChipDocument) -> "ChipHistoryDocument":
        """Create a history record from a ChipDocument using atomic upsert.

        This method performs an atomic upsert operation to handle concurrent writes.
        If a record already exists for today, it updates the existing record.
        Otherwise, it creates a new record.

        Args:
            chip_doc: The ChipDocument to create history from

        Returns:
            ChipHistoryDocument: The created or updated history record

        Raises:
            Exception: If database operation fails
        """
        today = local_now().strftime("%Y%m%d")

        try:
            # Try to insert a new document
            history_doc = cls(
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
            return cast("ChipHistoryDocument", history_doc.insert())

        except DuplicateKeyError as exc:
            # If duplicate key error occurs, find and update the existing document
            logger.info(
                f"History record already exists for chip {chip_doc.chip_id}, updating existing record"
            )
            existing_doc = cls.find_one(
                {
                    "project_id": chip_doc.project_id,
                    "chip_id": chip_doc.chip_id,
                    "recorded_date": today,
                }
            ).run()

            if existing_doc:
                # Update the existing document
                existing_doc.size = chip_doc.size
                existing_doc.user_id = chip_doc.user_id
                existing_doc.topology_id = chip_doc.topology_id
                existing_doc.installed_at = chip_doc.installed_at
                existing_doc.system_info = chip_doc.system_info
                return cast("ChipHistoryDocument", existing_doc.save())
            else:
                # This shouldn't happen, but handle it gracefully
                raise RuntimeError("Document not found after DuplicateKeyError") from exc

        except Exception as e:
            logger.error(f"Failed to create/update chip history: {e}")
            raise
