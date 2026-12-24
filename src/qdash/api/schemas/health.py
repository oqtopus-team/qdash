"""Schema of the liveness probe."""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """The server answers."""

    status: Literal["ok"]
