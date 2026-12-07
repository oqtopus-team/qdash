"""Values metric functions return, time bins, and color legends."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from qdash.api.metric_runtime.sdk.primitives import (
    MAX_SERIES_POINTS,
    TIME_BIN_UNITS,
    Quantity,
    color,
    timestamp,
    unit_name,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.api.metric_runtime import types as rt
    from qdash.api.metric_runtime.sdk.context import Measurement


@dataclass(frozen=True)
class CellResult:
    """A metric value with an optional color and details.

    Attributes:
        value: A number in the declared unit, a pint Quantity, or ``None``.
        color: ``#RGB`` or ``#RRGGBB``; the renderer picks a color when omitted.
        assessment: Details shown for the cell. Optional keys: ``label`` (str),
            ``checks`` (list of ``(label, value)``), ``estimates`` (list of str) and
            ``count`` (int sample count). A ``None`` value with an assessment is shown
            as missing together with its explanation.
    """

    value: Any
    color: str | None = None
    assessment: dict[str, Any] | None = None


@dataclass(frozen=True)
class SeriesPoint:
    """One point of a time series metric.

    Attributes:
        timestamp: Where the point is drawn: an ISO 8601 string or datetime with a timezone,
            within ``[ctx.start, ctx.end]``.
        value: A number in the declared unit, a pint Quantity, or ``None`` for a gap. Gaps
            are never joined to their neighbours when drawn.
        count: Number of observations behind the value, or ``None`` when unknown.
        status: ``ok`` (has a value), ``no_data`` or ``insufficient`` (no value). When
            omitted it is ``ok`` for a value, ``no_data`` for no value with no observations
            and ``insufficient`` for no value with observations.
        reason: Short explanation shown with the point, for example why it is a gap.
        start: Inclusive start of the time bin the point summarizes, or ``None``.
        end: End of that bin, or ``None``. Give both bounds or neither.

    The worker checks every field when the metric returns; see :class:`SeriesResult`.
    """

    timestamp: str | datetime
    value: Any = None
    count: int | None = None
    status: str | None = None
    reason: str | None = None
    start: str | datetime | None = None
    end: str | datetime | None = None


@dataclass(frozen=True)
class SeriesResult:
    """What a ``result="series"`` metric returns for one target.

    Attributes:
        points: :class:`SeriesPoint` values with strictly increasing timestamps inside the
            period, at most :data:`MAX_SERIES_POINTS`. Points are never resampled, sorted,
            interpolated or dropped: a series that breaks a rule makes its target an error.
        label: Short description shown with the series, such as ``"daily median"``.
        assessment: Details in the shape of ``CellResult.assessment``.
    """

    points: Any
    label: str | None = None
    assessment: dict[str, Any] | None = None


@dataclass(frozen=True)
class TimeBin:
    """One UTC time bin of :func:`time_bins`, clipped to the period.

    Attributes:
        start: Inclusive start: the bin's nominal start, or the period start for the first bin.
        end: Exclusive end: the next bin's nominal start, or the period end for the last bin,
            which is inclusive so that an observation at the period end is counted.
        nominal_start: Start of the whole day or week (00:00 UTC; weeks start on Monday).
        nominal_end: End of the whole day or week.
        last: Whether this is the last bin of the period.
    """

    start: datetime
    end: datetime
    nominal_start: datetime
    nominal_end: datetime
    last: bool = False

    @property
    def partial(self) -> bool:
        """Whether the period cuts this bin short."""
        return self.start > self.nominal_start or self.end < self.nominal_end

    def contains(self, moment: str | datetime) -> bool:
        """Whether ``moment`` falls in the bin (``start <= moment < end``; last bin inclusive)."""
        value = timestamp(moment)
        return self.start <= value < self.end or (self.last and value == self.end)

    def select(self, measurements: Iterable[Measurement]) -> list[Measurement]:
        """The measurements whose timestamp falls in the bin, in their original order."""
        return [item for item in measurements if self.contains(item.timestamp)]


def time_bins(start: str | datetime, end: str | datetime, every: str = "day") -> list[TimeBin]:
    """Split ``[start, end]`` into UTC day or week bins, oldest first.

    Days start at 00:00 UTC; weeks start on Monday 00:00 UTC (ISO weeks). The first and last
    bins are clipped to the period and report ``partial``. Every instant of the period falls
    in exactly one bin.

    Args:
        start: Period start with a timezone, usually ``ctx.start``.
        end: Period end with a timezone, usually ``ctx.end``.
        every: ``"day"`` or ``"week"``.

    Raises:
        ValueError: On a missing timezone, ``start`` after ``end``, an unknown ``every``, or
            more than :data:`MAX_SERIES_POINTS` bins.
    """
    lower, upper = timestamp(start), timestamp(end)
    if lower > upper:
        raise ValueError("Start must be before end")
    if every not in TIME_BIN_UNITS:
        raise ValueError(f"every must be one of {', '.join(TIME_BIN_UNITS)}")
    step = timedelta(days=1 if every == "day" else 7)
    nominal = lower.replace(hour=0, minute=0, second=0, microsecond=0)
    if every == "week":
        nominal -= timedelta(days=nominal.weekday())
    bins: list[TimeBin] = []
    while True:
        nominal_end = nominal + step
        last = nominal_end >= upper
        bins.append(
            TimeBin(
                start=max(nominal, lower),
                end=upper if last else nominal_end,
                nominal_start=nominal,
                nominal_end=nominal_end,
                last=last,
            )
        )
        if len(bins) > MAX_SERIES_POINTS:
            raise ValueError(
                f"The period holds more than MAX_SERIES_POINTS = {MAX_SERIES_POINTS} {every} bins"
            )
        if last:
            return bins
        nominal = nominal_end


@dataclass(frozen=True)
class Legend:
    """Explains cell colors. Build it with :meth:`categorical` or :meth:`continuous`.

    A categorical legend does not assign colors; set them with ``CellResult.color``. A
    continuous legend is a color scale the renderer interpolates over the value.

    Raises:
        ValueError: If the kind, entries, colors or stop order are invalid.
    """

    kind: Literal["categorical", "continuous"]
    entries: tuple[tuple[Any, ...], ...]

    def __post_init__(self) -> None:
        if self.kind not in ("categorical", "continuous") or not self.entries:
            raise ValueError("Invalid legend")
        previous = -math.inf
        for entry in self.entries:
            if len(entry) != 2:
                raise ValueError("Legend entries must have two items")
            if self.kind == "categorical":
                color(entry[0])
                if not isinstance(entry[1], str):
                    raise ValueError("Legend labels must be strings")
            else:
                if (
                    type(entry[0]) not in (int, float)
                    or not math.isfinite(entry[0])
                    or entry[0] <= previous
                ):
                    raise ValueError("Color stops must be finite and strictly increasing")
                previous = entry[0]
                color(entry[1])
        if self.kind == "continuous" and len(self.entries) < 2:
            raise ValueError("A continuous legend needs at least two stops")

    @classmethod
    def categorical(cls, items: list[tuple[str, str]]) -> Legend:
        """Build a categorical legend from non-empty ``(color, label)`` items."""
        return cls("categorical", tuple(tuple(item) for item in items))

    @classmethod
    def continuous(cls, stops: list[tuple[float, str]]) -> Legend:
        """Build a color scale from at least two ``(value, color)`` stops.

        Values are finite, strictly increasing and in the metric's declared unit.
        """
        return cls("continuous", tuple(tuple(stop) for stop in stops))

    def serialize(self, declared: str, output: str) -> rt.SerializedLegendDict:
        """Return the legend for display, converting continuous stops to ``output``."""
        if self.kind == "categorical":
            return {
                "kind": self.kind,
                "items": [{"color": color(c), "label": label} for c, label in self.entries],
                "stops": [],
            }
        stops: list[rt.LegendStopDict] = []
        previous = -math.inf
        for value, shade in self.entries:
            converted = float(Quantity(value, unit_name(declared)).to(unit_name(output)).magnitude)
            if not math.isfinite(converted) or converted <= previous:
                raise ValueError("Converted legend stops must be finite and strictly increasing")
            previous = converted
            stops.append({"value": converted, "color": color(shade)})
        return {"kind": self.kind, "items": [], "stops": stops}
