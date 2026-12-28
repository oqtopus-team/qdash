from datetime import datetime
from typing import Annotated, ClassVar, Literal

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ChipDocument(Document):
    """Data model for a chip.

    Qubit and coupling data are stored in separate QubitDocument and CouplingDocument
    collections for scalability (256+ qubits).

    Attributes
    ----------
        project_id (str): The owning project identifier (required).
        chip_id (str): The chip ID. e.g. "chip1".
        size (int): The size of the chip.
        installed_at (str): The time when the system information was created.
        system_info (SystemInfo): The system information.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    chip_id: str = Field("SAMPLE", description="The chip ID")
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    size: int = Field(64, description="The size of the chip")
    current_cooldown_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "ID of the cool-down cycle the chip is currently loaded in. "
                "Updated by cool-down assign/unassign endpoints. None when the "
                "chip is not in any active cool-down."
            ),
        ),
    ]
    activity_status: Annotated[
        Literal["active", "inactive"],
        Field(
            default="active",
            description="Whether the chip is currently used as an operational/display target.",
        ),
    ]
    topology_id: str | None = Field(
        None, description="Topology template ID (e.g., 'square-lattice-mux-64')"
    )
    installed_at: Annotated[
        datetime, Field(default_factory=now, description="The time when the chip was installed")
    ]

    system_info: Annotated[SystemInfoModel, Field(description="The system information")]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "chip"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING)],
                unique=True,
            ),
            IndexModel(
                [("project_id", ASCENDING), ("username", ASCENDING), ("installed_at", DESCENDING)]
            ),
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING), ("installed_at", DESCENDING)]
            ),
        ]
