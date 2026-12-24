"""Execution activity buckets and calendar-day windows in a client's time zone."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from qdash.api.schemas.execution import (
    ExecutionActivityDay,
    ExecutionActivityGranularity,
    ExecutionActivityResponse,
)

if TYPE_CHECKING:
    from qdash.repository.execution_history import MongoExecutionHistoryRepository

# Execution statuses folded into the activity chart's buckets; anything else counts as "other".
_ACTIVITY_BUCKET_BY_STATUS: dict[str, str] = {
    "completed": "completed",
    "failed": "failed",
    "running": "running",
    "cancelling": "running",
    "scheduled": "scheduled",
    "pending": "scheduled",
    "cancelled": "cancelled",
}


# Hours per activity bucket. Both divide a day evenly, so buckets start on local wall-clock
# hours that are multiples of the length (00:00, 06:00, 12:00, 18:00 for 6-hour buckets).
_ACTIVITY_BUCKET_HOURS: dict[str, int] = {"day": 24, "6h": 6}
# Longest window 6-hour buckets are served for: 31 days, 124 buckets.
MAX_SIX_HOUR_ACTIVITY_DAYS = 31


def _activity_now(zone: ZoneInfo) -> datetime:
    """Current time in ``zone``; a seam so tests can pin the activity window."""
    return datetime.now(tz=zone)


class _ActivitySlots:
    """Numbering of the activity buckets of one length in one zone.

    Bucket ``n`` starts on day ``n // per_day`` (a proleptic Gregorian ordinal) at local
    hour ``(n % per_day) * hours``, so consecutive numbers are consecutive buckets.
    """

    def __init__(self, zone: ZoneInfo, hours: int) -> None:
        self.zone = zone
        self.hours = hours
        self.per_day = 24 // hours

    def index_of(self, moment: datetime) -> int:
        """Number of the bucket whose local wall-clock span contains ``moment``."""
        local = moment.astimezone(self.zone)
        return self.index_of_local(local.date(), local.hour)

    def index_of_local(self, day: date, hour: int) -> int:
        """Number of the bucket holding local wall-clock ``hour`` of ``day``."""
        return day.toordinal() * self.per_day + hour // self.hours

    def day_of(self, index: int) -> date:
        return date.fromordinal(index // self.per_day)

    def start_of(self, index: int) -> datetime:
        """Start of bucket ``index`` as an aware local datetime.

        A boundary that falls in a DST gap resolves to the instant the clocks jump, and
        the round trip through UTC renders it with the offset in force at that instant.
        """
        naive = datetime.combine(self.day_of(index), time(hour=(index % self.per_day) * self.hours))
        return naive.replace(tzinfo=self.zone).astimezone(UTC).astimezone(self.zone)


def _resolve_zone(timezone: str) -> ZoneInfo:
    """Return the IANA zone, or a 400 the client can act on."""
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Unknown time zone: {timezone}") from exc


def _day_window(date: str, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC bounds ``[start, end)`` of the calendar day ``date`` (YYYYMMDD) in ``zone``."""
    try:
        day = datetime.strptime(date, "%Y%m%d").date()  # noqa: DTZ007 - date only
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid date: {date}; expected YYYYMMDD"
        ) from exc
    start = datetime.combine(day, time.min, tzinfo=zone)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def day_window(date: str, timezone: str) -> tuple[datetime, datetime]:
    """UTC bounds of the calendar day ``date`` (YYYYMMDD) in ``timezone``, or a 400."""
    return _day_window(date, _resolve_zone(timezone))


def optional_day_window(date: str | None, timezone: str) -> tuple[datetime, datetime] | None:
    """``day_window`` of a list filter, or None when no day is requested."""
    if date is None or date == "":
        return None
    return day_window(date, timezone)


def execution_activity(
    history_repo: MongoExecutionHistoryRepository,
    project_id: str,
    chip_id: str | None,
    days: int,
    timezone: str,
    granularity: ExecutionActivityGranularity,
) -> ExecutionActivityResponse:
    """Count executions per bucket; see ``ExecutionService.get_execution_activity``."""
    hours = _ACTIVITY_BUCKET_HOURS.get(granularity)
    if hours is None:
        raise HTTPException(status_code=400, detail=f"Unknown granularity: {granularity}")
    if days < 1:
        raise HTTPException(status_code=400, detail="days must be at least 1")
    if granularity == "6h" and days > MAX_SIX_HOUR_ACTIVITY_DAYS:
        raise HTTPException(
            status_code=400,
            detail=(f"6-hour buckets cover at most {MAX_SIX_HOUR_ACTIVITY_DAYS} days; got {days}"),
        )
    zone = _resolve_zone(timezone)
    slots = _ActivitySlots(zone, hours)
    last = slots.index_of(_activity_now(zone))
    first = last - days * slots.per_day + 1

    buckets: dict[int, ExecutionActivityDay] = {}
    for index in range(first, last + 1):
        buckets[index] = ExecutionActivityDay(
            date=slots.day_of(index).isoformat(),
            start=slots.start_of(index).astimezone(UTC),
            end=slots.start_of(index + 1).astimezone(UTC),
        )
    # MongoDB counts per local hour and status; an hour lies inside one bucket because
    # buckets start on whole local hours, so each count lands in the bucket of its hour.
    hour_counts = history_repo.count_started_by_local_hour(
        project_id=project_id,
        chip_id=chip_id,
        since=slots.start_of(first).astimezone(UTC),
        timezone=zone.key,
    )
    for row in hour_counts:
        local_day = date(row.year, 1, 1) + timedelta(days=row.day_of_year - 1)
        bucket = buckets.get(slots.index_of_local(local_day, row.hour))
        if bucket is None:
            continue
        field = _ACTIVITY_BUCKET_BY_STATUS.get(row.status, "other")
        setattr(bucket, field, getattr(bucket, field) + row.count)
        bucket.total += row.count

    return ExecutionActivityResponse(
        chip_id=chip_id,
        days=days,
        timezone=timezone,
        granularity=granularity,
        since=slots.day_of(first).isoformat(),
        until=slots.day_of(last).isoformat(),
        buckets=list(buckets.values()),
    )
