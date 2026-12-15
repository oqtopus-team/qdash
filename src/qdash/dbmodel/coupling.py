from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel._calib_target import (
    calib_target_query,
    merge_calib_data,
    save_calib_edit,
    save_status,
)
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.odm import Document


class CouplingDocument(Document):
    """Coupling document.

    Attributes
    ----------
        project_id (str): The owning project identifier (required).
        qid (str): The coupling ID. e.g. "0-1".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the coupling. e.g. {"coupling_strength": 0.1}.
        calibrated_at (str): The time when the coupling was calibrated. e.g. "2021-01-01T00:00:00Z".
        system_info (SystemInfo): The system information. e.g. {"created_at": "2021-01-01T00:00:00Z", "updated_at": "2021-01-01T00:00:00Z"}.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    qid: Annotated[str, Field(description="The coupling ID")]
    status: str = Field("pending", description="The status of the coupling")
    chip_id: Annotated[str, Field(description="The chip ID")]
    data: Annotated[dict[str, Any], Field(description="The data of the coupling")]
    note: Annotated[
        NoteModel,
        Field(
            default_factory=NoteModel, description="Free-form user note attached to this coupling"
        ),
    ]
    metric_notes: Annotated[
        dict[str, NoteModel],
        Field(default_factory=dict, description="Per-metric notes keyed by metric_key"),
    ]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "coupling"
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
    ) -> "CouplingDocument":
        query = calib_target_query(
            project_id=project_id, username=username, qid=qid, chip_id=chip_id
        )
        doc = cls.find_one(query).run()
        if doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        return doc

    def _record_history(self) -> None:
        CouplingHistoryDocument.create_history(
            CouplingModel(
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
    ) -> "CouplingDocument":
        """Update the CouplingDocument's calibration data with new values."""
        coupling_doc = cls._find_target(
            username=username, qid=qid, chip_id=chip_id, project_id=project_id
        )
        coupling_doc.data = merge_calib_data(coupling_doc.data, output_parameters)
        save_calib_edit(coupling_doc, username)
        coupling_doc._record_history()
        return coupling_doc

    @classmethod
    def delete_calib_parameter(
        cls,
        username: str,
        qid: str,
        chip_id: str,
        parameter_name: str,
        project_id: str | None,
    ) -> "CouplingDocument":
        """Delete one current calibration parameter and record a history snapshot."""
        coupling_doc = cls._find_target(
            username=username, qid=qid, chip_id=chip_id, project_id=project_id
        )
        if parameter_name not in coupling_doc.data:
            raise ValueError(f"Parameter {parameter_name} not found for coupling {qid}")
        coupling_doc.data.pop(parameter_name)
        save_calib_edit(coupling_doc, username)
        coupling_doc._record_history()
        return coupling_doc

    @classmethod
    def update_status(cls, qid: str, chip_id: str, status: str) -> "CouplingDocument":
        """Update the CouplingDocument's status."""
        coupling_doc = cls.find_one({"qid": qid, "chip_id": chip_id}).run()
        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        save_status(coupling_doc, status)
        return coupling_doc
