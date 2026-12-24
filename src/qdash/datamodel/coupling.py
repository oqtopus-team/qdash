from pydantic import BaseModel, Field

from qdash.datamodel.field_types import CalibrationData


class CouplingModel(BaseModel):
    """Data model for a coupling.

    Attributes
    ----------
        qid (str): The coupling ID. e.g. "0-1".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the coupling. e.g. {"coupling_strength": 0.1}.

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    user_id: str | None = Field(default=None, description="Creator user ID")
    username: str | None = Field(None, description="Creator username snapshot")
    qid: str = Field(..., description="The coupling ID")
    status: str = Field(default="pending", description="The status of the coupling")
    chip_id: str | None = Field(None, description="The chip ID")
    data: CalibrationData = Field(
        ...,
        description="The data of the coupling; non-finite stored floats read as missing",
    )
