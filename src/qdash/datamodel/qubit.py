import math
from collections.abc import Mapping

from pydantic import BaseModel, Field

from qdash.datamodel.field_types import CalibrationData


class QubitModel(BaseModel):
    """Model for a qubit.

    Attributes
    ----------
        qubit_id (str): The qubit ID. e.g. "0".
        status (str): The status of the qubit.
        data (dict): The data of the qubit.

    """

    project_id: str | None = Field(None, description="Owning project identifier")
    user_id: str | None = Field(default=None, description="Creator user ID")
    username: None | str = Field(None, description="Creator username snapshot")
    qid: str = Field(..., description="The qubit ID")
    status: str = Field(default="pending", description="The status of the qubit")
    chip_id: str | None = Field(None, description="The chip ID")
    data: CalibrationData = Field(..., description="The data of the qubit")

    def get_qubit_frequency(self) -> float | None:
        """The qubit frequency, or ``None`` when it is missing or not a finite number.

        A measured ``0`` is returned as ``0.0``, never confused with a missing value.
        """
        record = self.data.get("qubit_frequency")
        if not isinstance(record, Mapping):
            return None
        raw = record.get("value")
        if raw is None or isinstance(raw, bool) or not isinstance(raw, int | float):
            return None
        value = float(raw)
        return value if math.isfinite(value) else None
