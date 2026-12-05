from typing import Annotated, Any, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.lookups import user_id_for_username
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
            IndexModel([("project_id", ASCENDING), ("chip_id", ASCENDING)]),
        ]

    @staticmethod
    def merge_calib_data(existing: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        """Merge calibration data recursively."""
        for key, value in new.items():
            if key in existing and isinstance(existing[key], dict) and isinstance(value, dict):
                existing[key] = CouplingDocument.merge_calib_data(existing[key], value)
            else:
                existing[key] = value
        return existing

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
        if project_id is not None:
            query = {"project_id": project_id, "qid": qid, "chip_id": chip_id}
        else:
            query = {"username": username, "qid": qid, "chip_id": chip_id}
        coupling_doc = cast("CouplingDocument | None", cls.find_one(query).run())

        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        coupling_doc.user_id = user_id_for_username(username)
        coupling_doc.username = username
        coupling_doc.data = CouplingDocument.merge_calib_data(coupling_doc.data, output_parameters)
        coupling_doc.system_info.update_time()
        coupling_doc.save()
        # Create history entry for the updated coupling
        coupling_model = CouplingModel(
            project_id=coupling_doc.project_id,
            user_id=coupling_doc.user_id,
            qid=qid,
            chip_id=chip_id,
            data=coupling_doc.data,
            username=username,
        )
        CouplingHistoryDocument.create_history(coupling_model)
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
        query = (
            {"project_id": project_id, "qid": qid, "chip_id": chip_id}
            if project_id is not None
            else {"username": username, "qid": qid, "chip_id": chip_id}
        )
        coupling_doc = cast("CouplingDocument | None", cls.find_one(query).run())
        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        if parameter_name not in coupling_doc.data:
            raise ValueError(f"Parameter {parameter_name} not found for coupling {qid}")

        coupling_doc.user_id = user_id_for_username(username)
        coupling_doc.username = username
        coupling_doc.data.pop(parameter_name)
        coupling_doc.system_info.update_time()
        coupling_doc.save()
        CouplingHistoryDocument.create_history(
            CouplingModel(
                project_id=coupling_doc.project_id,
                user_id=coupling_doc.user_id,
                qid=qid,
                chip_id=chip_id,
                data=coupling_doc.data,
                username=username,
            )
        )
        return coupling_doc

    @classmethod
    def update_status(cls, qid: str, chip_id: str, status: str) -> "CouplingDocument":
        """Update the CouplingDocument's status."""
        coupling_doc = cast(
            "CouplingDocument | None", cls.find_one({"qid": qid, "chip_id": chip_id}).run()
        )
        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        coupling_doc.status = status
        coupling_doc.save()
        return coupling_doc
