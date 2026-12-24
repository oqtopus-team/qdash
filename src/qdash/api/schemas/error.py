"""Error response schemas for API endpoints."""

from __future__ import (
    annotations,
)

from fastapi import HTTPException
from pydantic import BaseModel, Field


class InternalServerError(HTTPException):
    """Internal server error exception.

    Use this to raise a 500 error from within endpoint handlers.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=500, detail=detail)


class Detail(BaseModel):
    """A simple message response.

    Args:
    ----
        BaseModel: The base class for Pydantic models.

    Attributes:
    ----------
        message (str): The message to return.

    """

    detail: str


class OperationErrorDetail(Detail):
    """Error body of a failed operation.

    ``detail`` is a message safe to show users. An unexpected failure also carries ``code``,
    naming the failed operation, and ``error_id``, the ID under which the server logged the
    cause; endpoints that do not report one yet return ``detail`` alone.
    """

    code: str | None = Field(
        default=None,
        description="Stable code of the failed operation, e.g. file_read_failed",
    )
    error_id: str | None = Field(
        default=None,
        description="Opaque ID of the server log entry recording the cause",
    )
