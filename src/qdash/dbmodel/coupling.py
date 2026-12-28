from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.note import NoteModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel._calib_target import save_status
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
    data_revision: Annotated[
        int,
        Field(
            default=0,
            description=(
                "Incremented by every calibration state write of data; 0 until the first one"
            ),
        ),
    ]
    data_revisions: Annotated[
        dict[str, int],
        Field(
            default_factory=dict,
            description="Per-parameter write counters, incremented with data_revision",
        ),
    ]
    data_unsettled: Annotated[
        dict[str, Any],
        Field(
            default_factory=dict,
            description=(
                "Per-parameter rollback bookkeeping, present only while writes of the "
                "parameter wait for their history snapshot: the last settled value and "
                "revision, and the revisions still pending"
            ),
        ),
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

    @classmethod
    def update_status(cls, qid: str, chip_id: str, status: str) -> "CouplingDocument":
        """Update the CouplingDocument's status."""
        coupling_doc = cls.find_one({"qid": qid, "chip_id": chip_id}).run()
        if coupling_doc is None:
            raise ValueError(f"Coupling {qid} not found in chip {chip_id}")
        save_status(coupling_doc, status)
        return coupling_doc
