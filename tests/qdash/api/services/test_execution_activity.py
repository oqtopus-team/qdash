"""Tests for folding MongoDB's per-local-hour counts into execution activity buckets."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

from qdash.api.services.execution import activity
from qdash.repository.execution_history import ExecutionHourCountRow

if TYPE_CHECKING:
    import pytest

    from qdash.repository.execution_history import MongoExecutionHistoryRepository

KOLKATA = ZoneInfo("Asia/Kolkata")


class _HourCounts:
    def __init__(self, rows: list[ExecutionHourCountRow]) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    def count_started_by_local_hour(self, **kwargs: Any) -> list[ExecutionHourCountRow]:
        self.calls.append(kwargs)
        return self.rows


def _row(day_of_year: int, hour: int, status: str, count: int) -> ExecutionHourCountRow:
    return ExecutionHourCountRow(
        year=2026, day_of_year=day_of_year, hour=hour, status=status, count=count
    )


def test_hour_counts_fill_local_buckets_and_keep_empty_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        activity, "_activity_now", lambda zone: datetime(2026, 12, 3, 14, 0, tzinfo=zone)
    )
    # Day 336 is 2 December 2026, day 337 is 3 December.
    repo = _HourCounts(
        [
            _row(336, 0, "completed", 2),
            _row(336, 5, "cancelling", 1),
            _row(336, 6, "failed", 3),
            _row(337, 13, "mystery", 1),
            # Before the window: dropped.
            _row(330, 12, "completed", 9),
        ]
    )

    result = activity.execution_activity(
        cast("MongoExecutionHistoryRepository", repo),
        project_id="project-1",
        chip_id="chip-1",
        days=3,
        timezone="Asia/Kolkata",
        granularity="6h",
    )

    assert repo.calls == [
        {
            "project_id": "project-1",
            "chip_id": "chip-1",
            # Twelve 6-hour buckets back from 3 December 12:00 local start 30 November 18:00.
            "since": datetime(2026, 11, 30, 18, 0, tzinfo=KOLKATA),
            "timezone": "Asia/Kolkata",
        }
    ]
    assert len(result.buckets) == 12
    by_start = {b.start.astimezone(KOLKATA).strftime("%d %H"): b for b in result.buckets}
    assert (by_start["02 00"].completed, by_start["02 00"].running) == (2, 1)
    assert by_start["02 00"].total == 3
    assert (by_start["02 06"].failed, by_start["02 06"].total) == (3, 3)
    assert (by_start["03 12"].other, by_start["03 12"].total) == (1, 1)
    assert sum(b.total for b in result.buckets) == 7
    assert by_start["30 18"].total == 0
