from typing import Annotated, Any, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import local_now
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.lookups import current_cooldown_id, user_id_for_username
from qdash.dbmodel.odm import Document


class QubitHistoryDocument(Document):
    """Data model for qubit history.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        qid (str): The qubit ID. e.g. "0".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the qubit.
        status (str): The status of the qubit.
        system_info (SystemInfo): The system information.
        recorded_date (str): The date when this history record was created (YYYYMMDD).

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    qid: Annotated[str, Field(description="The qubit ID")]
    status: Annotated[str, Field(description="The status of the qubit")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    data: Annotated[dict[str, Any], Field(description="The data of the qubit")]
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

        name = "qubit_history"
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
    def create_history(cls, qubit: QubitModel) -> "QubitHistoryDocument":
        """Create a history record from a QubitDocument."""
        today = local_now().strftime("%Y%m%d")
        cooldown_id = current_cooldown_id(project_id=qubit.project_id, chip_id=qubit.chip_id)
        username = qubit.username
        if username is None:
            msg = "QubitDocument.username is required to create history"
            raise ValueError(msg)
        user_id = qubit.user_id or user_id_for_username(username)
        existing_history = cast(
            "QubitHistoryDocument | None",
            cls.find_one(
                {
                    "project_id": qubit.project_id,
                    "chip_id": qubit.chip_id,
                    "qid": qubit.qid,
                    "recorded_date": today,
                }
            ).run(),
        )
        if existing_history is not None:
            history = existing_history
            history.user_id = user_id
            history.username = username
            history.data = qubit.data
            history.status = qubit.status
            history.cooldown_id = cooldown_id
        else:
            # Create a new history record
            history = cls(
                project_id=qubit.project_id,
                user_id=user_id,
                username=username,
                qid=qubit.qid,
                status=qubit.status,
                chip_id=qubit.chip_id,
                data=qubit.data,
                cooldown_id=cooldown_id,
                system_info=SystemInfoModel(),
            )
        history.save()
        return history
