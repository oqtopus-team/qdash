from typing import Annotated, Any, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import local_now
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import current_cooldown_id, user_id_for_username
from qdash.dbmodel.odm import Document


class CouplingHistoryDocument(Document):
    """Data model for coupling history.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        qid (str): The coupling ID. e.g. "0-1".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the coupling.
        status (str): The status of the coupling.
        system_info (SystemInfo): The system information.
        recorded_date (str): The date when this history record was created (YYYYMMDD).

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    qid: Annotated[str, Field(description="The coupling ID")]
    status: Annotated[str, Field(description="The status of the coupling")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    data: Annotated[dict[str, Any], Field(description="The data of the coupling")]
    cooldown_id: Annotated[
        str,
        Field(
            default="",
            description=(
                "Cool-down cycle this snapshot belongs to (denormalized from chip.current_cooldown_id)."
            ),
        ),
    ]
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

        name = "coupling_history"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("qid", ASCENDING),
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
    def create_history(cls, coupling: CouplingModel) -> "CouplingHistoryDocument":
        """Create a history record from a CouplingDocument."""
        today = local_now().strftime("%Y%m%d")
        cooldown_id = current_cooldown_id(project_id=coupling.project_id, chip_id=coupling.chip_id)
        username = coupling.username
        if username is None:
            msg = "CouplingDocument.username is required to create history"
            raise ValueError(msg)
        user_id = coupling.user_id or user_id_for_username(username)
        existing_history = cast(
            "CouplingHistoryDocument | None",
            cls.find_one(
                {
                    "project_id": coupling.project_id,
                    "chip_id": coupling.chip_id,
                    "qid": coupling.qid,
                    "recorded_date": today,
                }
            ).run(),
        )
        if existing_history is not None:
            history = existing_history
            history.user_id = user_id
            history.username = username
            history.data = coupling.data
            history.status = coupling.status
            history.cooldown_id = cooldown_id
        else:
            history = cls(
                project_id=coupling.project_id,
                user_id=user_id,
                username=username,
                qid=coupling.qid,
                status=coupling.status,
                chip_id=coupling.chip_id,
                data=coupling.data,
                cooldown_id=cooldown_id,
                system_info=SystemInfoModel(),
            )
        history.save()
        return history
