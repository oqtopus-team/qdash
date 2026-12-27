"""Opaque pagination cursors of the cross-task result list."""

from __future__ import annotations

import base64
from datetime import UTC

import pydantic

from qdash.api.lib.errors import ValidationError
from qdash.repository.task_result_record import TaskResultPosition


class _CursorPayload(pydantic.BaseModel):
    """The start time and task ID of the last result a page returned."""

    s: pydantic.AwareDatetime
    t: str


def encode_cursor(position: TaskResultPosition) -> str:
    """Return ``position`` as URL-safe Base64 JSON without padding."""
    payload = _CursorPayload(s=position.start_at, t=position.task_id)
    return base64.urlsafe_b64encode(payload.model_dump_json().encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> TaskResultPosition:
    """Read a cursor made by ``encode_cursor``; anything else raises ``ValidationError``."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = _CursorPayload.model_validate_json(
            base64.b64decode(padded, altchars=b"-_", validate=True)
        )
        # A time next to the ends of the calendar has no equivalent in UTC.
        start_at = payload.s.astimezone(UTC)
    except (ValueError, OverflowError) as err:
        raise ValidationError("Invalid cursor") from err
    return TaskResultPosition(start_at=start_at, task_id=payload.t)
