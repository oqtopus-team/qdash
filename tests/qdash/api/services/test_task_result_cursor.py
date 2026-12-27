"""Tests for the pagination cursors of the task result list."""

import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal

import pytest

from qdash.api.lib.errors import ValidationError
from qdash.api.services.task_result_cursor import decode_cursor, encode_cursor
from qdash.repository.task_result_record import TaskResultPosition

START = datetime(2026, 5, 5, 9, 30, 0, 123000, tzinfo=UTC)


def _encoded(payload: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


@pytest.mark.parametrize("sort_order", ["desc", "asc"])
@pytest.mark.parametrize("task_id", ["task-1", "a", "ab", "abc", "\u30bf\u30b9\u30af>>>???"])
def test_a_cursor_round_trips_and_needs_no_url_escaping(
    task_id: str, sort_order: Literal["desc", "asc"]
) -> None:
    position = TaskResultPosition(start_at=START, task_id=task_id)

    cursor = encode_cursor(position, sort_order=sort_order)

    assert cursor.replace("-", "").replace("_", "").isalnum()
    assert decode_cursor(cursor, expected_sort_order=sort_order) == position


@pytest.mark.parametrize(("made_in", "used_in"), [("desc", "asc"), ("asc", "desc")])
def test_decode_cursor_rejects_a_cursor_of_the_other_order(
    made_in: Literal["desc", "asc"], used_in: Literal["desc", "asc"]
) -> None:
    cursor = encode_cursor(TaskResultPosition(start_at=START, task_id="task-1"), sort_order=made_in)

    with pytest.raises(ValidationError) as error:
        decode_cursor(cursor, expected_sort_order=used_in)

    assert (error.value.status_code, error.value.detail) == (400, "Invalid cursor")


def test_decode_cursor_reads_padded_base64_json_and_other_time_zones() -> None:
    local = START.astimezone(timezone(timedelta(hours=9)))

    position = decode_cursor(
        _encoded({"s": local.isoformat(), "t": "task-1", "o": "desc"}), expected_sort_order="desc"
    )

    assert position == TaskResultPosition(start_at=START, task_id="task-1")
    assert position.start_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "cursor",
    [
        "not a cursor",
        "\u30bf\u30b9\u30af",
        "abcde",
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        _encoded([]),
        _encoded({"t": "task-1", "o": "desc"}),
        _encoded({"s": START.isoformat(), "o": "desc"}),
        _encoded({"s": None, "t": "task-1", "o": "desc"}),
        _encoded({"s": "yesterday", "t": "task-1", "o": "desc"}),
        _encoded({"s": "2026-05-05T09:30:00", "t": "task-1", "o": "desc"}),
        _encoded({"s": "0001-01-01T00:00:00+09:00", "t": "task-1", "o": "desc"}),
        _encoded({"s": START.isoformat(), "t": {"$gt": ""}, "o": "desc"}),
        _encoded({"s": START.isoformat(), "t": "task-1"}),
        _encoded({"s": START.isoformat(), "t": "task-1", "o": None}),
        _encoded({"s": START.isoformat(), "t": "task-1", "o": "newest"}),
    ],
)
def test_decode_cursor_rejects_anything_else(cursor: str) -> None:
    with pytest.raises(ValidationError) as error:
        decode_cursor(cursor, expected_sort_order="desc")

    assert (error.value.status_code, error.value.detail) == (400, "Invalid cursor")
