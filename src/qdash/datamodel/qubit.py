import math
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, field_validator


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
    data: dict[str, Any] = Field(..., description="The data of the qubit")

    @field_validator("data", mode="before")
    @classmethod
    def sanitize_data(cls, v: object) -> dict[str, Any]:
        """Read NaN and infinities in stored data as missing (``None``); a stored 0 stays 0."""

        def replace_non_finite(obj: object) -> object:
            if isinstance(obj, float) and not math.isfinite(obj):
                return None
            if isinstance(obj, dict):
                return {k: replace_non_finite(val) for k, val in obj.items()}
            if isinstance(obj, list):
                return [replace_non_finite(val) for val in obj]
            return obj

        cleaned = replace_non_finite(v)
        if not isinstance(cleaned, dict):
            msg = "data must be a dictionary"
            raise TypeError(msg)
        return cleaned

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
