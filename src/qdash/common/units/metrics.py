"""Normalize stored metric values to the raw unit implied by ``metrics.yaml``.

A metric's ``(unit, scale)`` pair in ``metrics.yaml`` describes how the UI displays the raw
API value: ``display = raw * scale`` in ``unit``. Historical task results store a metric in
whatever unit the task recorded at the time, so records of one metric can mix ``GHz`` and
``MHz``. These helpers convert each record to the single raw unit the API returns, so
aggregations and charts compare like with like.

Only frequency and time metrics are normalized. Other units, such as ``%`` or ``a.u.``, have
no unit QDash would ever switch between, so their values pass through unchanged.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any, Final

from qdash.common.units.convert import convert_unit
from qdash.plugin_sdk import Unit, parse_unit
from qdash.plugin_sdk.units import FREQUENCY_UNITS, TIME_UNITS

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)


# Legacy calibration records spell kilohertz "KHz", which ``parse_unit`` rejects.
_LEGACY_UNITS: Final[dict[str, Unit]] = {"KHz": Unit.kHz}


def _parse(unit: Unit | str) -> Unit | None:
    if isinstance(unit, Unit):
        return unit
    if unit.strip() in _LEGACY_UNITS:
        return _LEGACY_UNITS[unit.strip()]
    try:
        return parse_unit(unit)
    except ValueError:
        return None


def resolve_metric_storage_unit(unit: Unit | str, scale: float) -> Unit | None:
    """Return the raw API unit for a metric displayed in ``unit`` after multiplying by ``scale``.

    For example ``("MHz", 1000)`` resolves to ``GHz`` and ``("μs", 1)`` to ``μs``. Returns
    ``None`` for units outside the frequency and time families, and for a scale that no unit
    of the family produces.
    """
    display = _parse(unit)
    if display in FREQUENCY_UNITS:
        family = FREQUENCY_UNITS
    elif display in TIME_UNITS:
        family = TIME_UNITS
    else:
        return None
    for candidate in family:
        if math.isclose(convert_unit(1.0, candidate, display), scale, rel_tol=1e-9):
            return candidate
    logger.warning("No raw unit displays as %s with scale %s", unit, scale)
    return None


def can_convert_metric_unit(from_unit: str | None, target_unit: Unit | None) -> bool:
    """Return whether a value recorded in ``from_unit`` converts to ``target_unit``."""
    if target_unit is None or from_unit is None or from_unit == "":
        return False
    source = _parse(from_unit)
    if source is None:
        return False
    try:
        convert_unit(1.0, source, target_unit)
    except ValueError:
        return False
    return True


def convert_metric_value(value: float, from_unit: str | None, target_unit: Unit | None) -> float:
    """Convert a stored metric value from its recorded unit to ``target_unit``.

    Returns ``value`` unchanged when there is no target, no recorded unit, or the recorded
    unit is unknown or in another dimension. A single legacy record must not fail a whole
    dashboard request, so mismatches are logged instead of raised.
    """
    if target_unit is None or from_unit is None or from_unit == "":
        return value
    source = _parse(from_unit)
    if source is None:
        logger.warning("Unknown metric unit %r; keeping value %r unconverted", from_unit, value)
        return value
    if source == target_unit:
        return value
    try:
        return convert_unit(value, source, target_unit)
    except ValueError as exc:
        logger.warning("Cannot convert metric value %r: %s", value, exc)
        return value


# A ``%`` metric stores raw 0..1 fractions recorded as ``a.u.`` and scales them for display.
_PERCENT_RECORDED_AS: Final = frozenset({"a.u."})


def is_compatible_metric_unit(recorded_unit: str | None, expected_unit: str | None) -> bool:
    """Whether a record in ``recorded_unit`` may be read as a metric declared in ``expected_unit``.

    A record or metric without a unit (legacy records, unconstrained metrics) is compatible,
    as are two spellings of one unit (``"us"`` and ``"μs"``, ``"KHz"`` and ``"kHz"``) and an
    ``a.u.`` fraction under a ``%`` metric. Any other pair, such as two custom units
    ``"dBm"`` and ``"mV"``, is not; frequency and time records of another scale are
    converted by :func:`metric_value_in_unit` when the metric has a raw unit.
    """
    if recorded_unit is None or expected_unit is None:
        return True
    recorded = recorded_unit.strip()
    expected = expected_unit.strip()
    if not recorded or not expected or recorded == expected:
        return True
    if expected == "%" and recorded in _PERCENT_RECORDED_AS:
        return True
    recorded_parsed = _parse(recorded)
    return recorded_parsed is not None and recorded_parsed == _parse(expected)


def metric_value_in_unit(
    value: Any, unit: Any, target_unit: Unit | None, *, expected_unit: str | None = None
) -> float | None:
    """Return a stored metric value in ``target_unit``, or ``None`` when it cannot be read.

    Non-numeric values, including bools, NaN, and infinities, and values recorded in a unit
    that does not convert to ``target_unit`` give ``None``, so they never enter an average or
    a chart. A record without a unit also gives ``None`` when there is a target: a frequency or
    time value whose scale is unknown must not be read as if it were in ``target_unit``. With
    no target, a number is returned unchanged unless its
    recorded unit is incompatible with the metric's ``expected_unit``
    (see :func:`is_compatible_metric_unit`).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if target_unit is None:
        if (
            isinstance(unit, str)
            and unit.strip()
            and expected_unit is not None
            and not is_compatible_metric_unit(unit, expected_unit)
        ):
            logger.warning(
                "Skipping metric value %r recorded in %r for a metric in %r",
                number,
                unit,
                expected_unit,
            )
            return None
        return number
    if not isinstance(unit, str) or not unit.strip():
        logger.warning(
            "Skipping metric value %r without a unit for a metric in %s", number, target_unit
        )
        return None
    if not can_convert_metric_unit(unit, target_unit):
        return None
    return convert_metric_value(number, unit, target_unit)


def merge_unit_average_buckets(
    buckets: Sequence[tuple[int, float, float | None]],
) -> tuple[float, float | None]:
    """Pool ``(count, mean, sample stddev)`` buckets that are already in one unit.

    Combines the buckets with the parallel variance formula of Chan et al., so the result
    equals the mean and sample standard deviation of all underlying values. The standard
    deviation is ``None`` when the buckets hold one value in total.

    Raises:
        ValueError: If ``buckets`` holds no values.
    """
    total = 0
    mean = 0.0
    m2 = 0.0
    for count, bucket_mean, bucket_stddev in buckets:
        if count <= 0:
            continue
        bucket_m2 = (bucket_stddev or 0.0) ** 2 * (count - 1)
        merged = total + count
        delta = bucket_mean - mean
        mean += delta * count / merged
        m2 += bucket_m2 + delta * delta * total * count / merged
        total = merged
    if total == 0:
        raise ValueError("Cannot merge average buckets without values")
    stddev = math.sqrt(m2 / (total - 1)) if total > 1 else None
    return mean, stddev
