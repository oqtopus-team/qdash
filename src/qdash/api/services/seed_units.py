"""Resolve the unit of a seed value and its canonical storage unit.

A backend's calibration parameters each have one canonical storage unit, such as ``MHz``
for ``qubit_anharmonicity``. Core never imports a plugin, so the unit is read from the
input declarations of the backend's task catalog, which records it statically.

Qubex parameter files are written in Qubex's base units, ``GHz`` for frequencies and
``ns`` for times, and some omit ``meta.unit``. Such a value is read in the base unit of
its parameter's family, never assumed to already be in the storage unit, and frequency
and time values are stored converted to the canonical unit.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Final, TypeVar

from qdash.common.units.convert import convert_unit, pint_unit_name
from qdash.plugin_sdk import Unit, UnitFamily, parse_unit, unit_family

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.api.schemas.task_file import TaskInfo

logger = logging.getLogger(__name__)

_Value = TypeVar("_Value")

QUBEX_BASE_UNITS: Final[dict[UnitFamily, Unit]] = {"frequency": Unit.GHz, "time": Unit.ns}

# Seed files hold human-entered decimals; converting -0.35953 GHz must store -359.53 MHz,
# not -359.53000000000003.
_SIGNIFICANT_DIGITS: Final = 12


def parse_frequency_or_time_unit(raw: object) -> Unit | None:
    """Return the frequency or time unit ``raw`` names, or ``None`` for any other text."""
    if isinstance(raw, Unit):
        unit = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            unit = parse_unit(pint_unit_name(raw))
        except ValueError:
            return None
    else:
        return None
    return unit if unit_family(unit) is not None else None


def _unit_key(unit: str) -> str:
    """One spelling per unit, so ``us`` and ``μs`` never count as a conflict."""
    parsed = parse_frequency_or_time_unit(unit)
    return parsed.value if parsed is not None else unit.strip()


def canonical_parameter_units(
    tasks: Iterable[TaskInfo], metric_units: Mapping[str, Unit | None] | None = None
) -> dict[str, str]:
    """Return the storage unit of each parameter the tasks read or the metrics describe.

    Task input declarations carry their unit. The task catalog lists output parameters by
    name only, so a parameter that tasks only write, such as ``t2_star`` or
    ``resonator_frequency``, takes its unit from ``metric_units``: the raw storage unit
    ``metrics.yaml`` implies for a frequency or time metric. A parameter whose sources
    disagree on the unit has no canonical unit and is left out, so nothing is converted on a
    guess.
    """
    declared: dict[str, set[str]] = {}
    for task in tasks:
        for key, metadata in task.input_parameters.items():
            name = metadata.get("parameter_name") or key
            unit = metadata.get("unit")
            if isinstance(name, str) and isinstance(unit, str) and unit.strip():
                declared.setdefault(name, set()).add(_unit_key(unit))
    for name, metric_unit in (metric_units or {}).items():
        if metric_unit is not None:
            declared.setdefault(name, set()).add(metric_unit.value)
    canonical: dict[str, str] = {}
    for name, units in declared.items():
        if len(units) == 1:
            canonical[name] = next(iter(units))
        else:
            logger.warning("Parameter %s is declared in several units: %s", name, sorted(units))
    return canonical


def seed_file_unit(declared_unit: str, canonical_unit: str | None) -> str:
    """Return the unit of a parameter file's values.

    A file without ``meta.unit`` holds a frequency or time parameter in Qubex's base unit
    and any other parameter in its canonical unit. Without a canonical unit, the unit stays
    unknown (empty).
    """
    if declared_unit.strip():
        return declared_unit.strip()
    if canonical_unit is None:
        return ""
    canonical = parse_frequency_or_time_unit(canonical_unit)
    if canonical is not None:
        family = unit_family(canonical)
        if family is not None:
            return QUBEX_BASE_UNITS[family].value
    return canonical_unit


def convert_seed_value(value: object, unit: str, target_unit: str) -> float | None:
    """Return ``value`` in ``unit`` converted to ``target_unit``, or ``None`` if it cannot be.

    Only finite numbers in two units of one frequency or time family convert.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    source = parse_frequency_or_time_unit(unit)
    target = parse_frequency_or_time_unit(target_unit)
    if (
        not math.isfinite(number)
        or source is None
        or target is None
        or unit_family(source) != unit_family(target)
    ):
        return None
    converted = convert_unit(number, source, target)
    return float(f"{converted:.{_SIGNIFICANT_DIGITS}g}")


def to_canonical_unit(
    value: _Value, unit: str, canonical_unit: str | None
) -> tuple[_Value | float, str]:
    """Return ``(value, unit)`` in the canonical storage unit when the two units convert.

    A value whose unit is not a frequency or time unit compatible with the canonical one
    is returned unchanged.
    """
    if canonical_unit is None:
        return value, unit
    converted = convert_seed_value(value, unit, canonical_unit)
    if converted is None:
        return value, unit
    target = parse_frequency_or_time_unit(canonical_unit)
    return converted, target.value if target is not None else canonical_unit
