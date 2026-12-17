from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.note import NoteModel
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel._calib_target import (
    calib_target_query,
    merge_calib_data,
    save_calib_edit,
    save_status,
)
from qdash.dbmodel.odm import Document
from qdash.dbmodel.qubit_history import QubitHistoryDocument


class QubitDocument(Document):
    """Data model for a qubit.

    Attributes
    ----------
        project_id (str): The owning project identifier (required).
        qid (str): The qubit ID. e.g. "0".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the qubit. e.g. {"qubit_frequency": 5.0}.
        calibrated_at (str): The time when the qubit was calibrated. e.g. "2021-01-01T00:00:00Z".
        system_info (SystemInfo): The system information. e.g. {"created_at": "2021-01-01T00:00:00Z", "updated_at": "2021-01-01T00:00:00Z"}.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    qid: Annotated[str, Field(description="The qubit ID")]
    status: str = Field("pending", description="The status of the qubit")
    chip_id: Annotated[str, Field(description="The chip ID")]
    data: Annotated[dict[str, Any], Field(description="The data of the qubit")]
    note: Annotated[
        NoteModel,
        Field(default_factory=NoteModel, description="Free-form user note attached to this qubit"),
    ]
    metric_notes: Annotated[
        dict[str, NoteModel],
        Field(
            default_factory=dict,
            description="Per-metric notes keyed by metric_key (e.g. 't1', 't2_echo')",
        ),
    ]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "qubit"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("qid", ASCENDING),
                ],
                unique=True,
            ),
        ]

    @staticmethod
    def merge_calib_data(existing: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        """Merge calibration data recursively."""
        return merge_calib_data(existing, new)

    @classmethod
    def _find_target(
        cls, *, username: str, qid: str, chip_id: str, project_id: str | None
    ) -> "QubitDocument":
        query = calib_target_query(
            project_id=project_id, username=username, qid=qid, chip_id=chip_id
        )
        doc = cls.find_one(query).run()
        if doc is None:
            raise ValueError(f"Qubit {qid} not found in chip {chip_id}")
        return doc

    def _record_history(self) -> None:
        QubitHistoryDocument.create_history(
            QubitModel(
                project_id=self.project_id,
                user_id=self.user_id,
                qid=self.qid,
                chip_id=self.chip_id,
                data=self.data,
                username=self.username,
            )
        )

    @classmethod
    def update_calib_data(
        cls,
        username: str,
        qid: str,
        chip_id: str,
        output_parameters: dict[str, Any],
        project_id: str | None,
    ) -> "QubitDocument":
        """Update the QubitDocument's calibration data with new values."""
        qubit_doc = cls._find_target(
            username=username, qid=qid, chip_id=chip_id, project_id=project_id
        )
        qubit_doc.data = merge_calib_data(qubit_doc.data, output_parameters)
        save_calib_edit(qubit_doc, username)
        qubit_doc._record_history()
        return qubit_doc

    @classmethod
    def delete_calib_parameter(
        cls,
        username: str,
        qid: str,
        chip_id: str,
        parameter_name: str,
        project_id: str | None,
    ) -> "QubitDocument":
        """Delete one current calibration parameter and record a history snapshot."""
        qubit_doc = cls._find_target(
            username=username, qid=qid, chip_id=chip_id, project_id=project_id
        )
        if parameter_name not in qubit_doc.data:
            raise ValueError(f"Parameter {parameter_name} not found for qubit {qid}")
        qubit_doc.data.pop(parameter_name)
        save_calib_edit(qubit_doc, username)
        qubit_doc._record_history()
        return qubit_doc

    @classmethod
    def update_status(cls, qid: str, chip_id: str, status: str) -> "QubitDocument":
        """Update the QubitDocument's status."""
        qubit_doc = cls.find_one({"qid": qid, "chip_id": chip_id}).run()
        if qubit_doc is None:
            raise ValueError(f"Qubit {qid} not found in chip {chip_id}")
        save_status(qubit_doc, status)
        return qubit_doc
