"""Canonical unit labels used by QDash task specs, metrics, and stored parameters.

A :class:`Unit` value is the exact string QDash stores in the database, the task catalog,
and the configuration files. Because ``Unit`` is a ``StrEnum``, a Pydantic field typed as
``Unit`` accepts exactly these strings and serializes back to them.

A field typed as :data:`UnitLabel` also accepts a custom unit label that ``Unit`` does not
list, such as ``"mV"`` or ``"dBm"``. :func:`normalize_unit_label` turns every spelling of a
canonical unit into its ``Unit`` member and keeps any other label as a plain string, which
QDash stores and displays but never converts.

:func:`convert_unit` scales values within the frequency and time families without a unit
library. The QDash server converts other units through ``qdash.common.units``.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from pydantic import BeforeValidator

if TYPE_CHECKING:
    from pydantic import GetJsonSchemaHandler
    from pydantic_core import CoreSchema

__all__ = [
    "FREQUENCY_UNITS",
    "MAX_UNIT_LABEL_LENGTH",
    "TIME_UNITS",
    "Unit",
    "UnitFamily",
    "UnitLabel",
    "convert_unit",
    "is_frequency_unit",
    "is_time_unit",
    "normalize_unit_label",
    "parse_unit",
    "require_finite_number",
    "scaled_unit",
    "unit_family",
]

UnitFamily = Literal["frequency", "time"]


class Unit(StrEnum):
    """A canonical QDash unit label."""

    Hz = "Hz"
    kHz = "kHz"  # noqa: N815 - canonical SI unit spelling
    MHz = "MHz"
    GHz = "GHz"
    s = "s"
    ms = "ms"
    # QDash writes microseconds with Greek mu (U+03BC). A backend that reads another
    # spelling converts the label when it writes its own files.
    us = "μs"
    ns = "ns"
    au = "a.u."
    percent = "%"
    dB = "dB"  # noqa: N815 - canonical unit spelling
    rad = "rad"
    MHz_per_au = "MHz/a.u."
    # QuEL-1 capture delay counts: ``ndelay`` steps of 128 ns and ``word`` steps of 8 ns.
    ndelay = "ndelay"
    word = "word"
    samples = "samples"
    none = ""

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        """Name each value after its member, for client generators that need identifiers.

        Values such as ``μs``, ``%`` and the empty string are not identifiers. Fern reads the
        ``x-fern-enum`` names and datamodel-code-generator the ``x-enum-varnames`` list, in
        ``enum`` order, instead of deriving names from the values.
        """
        schema = handler(core_schema)
        schema["x-fern-enum"] = {member.value: {"name": member.name} for member in cls}
        schema["x-enum-varnames"] = [member.name for member in cls]
        return schema


FREQUENCY_UNITS: Final[frozenset[Unit]] = frozenset({Unit.Hz, Unit.kHz, Unit.MHz, Unit.GHz})
TIME_UNITS: Final[frozenset[Unit]] = frozenset({Unit.s, Unit.ms, Unit.us, Unit.ns})

# Spellings other than the canonical value that name the same unit.
_UNIT_ALIASES: Final[dict[str, Unit]] = {
    "us": Unit.us,
    "µs": Unit.us,
}


def parse_unit(raw: str) -> Unit:
    """Return the canonical unit for ``raw``.

    Accepts the canonical values and the microsecond spellings ``us`` and ``µs`` (U+00B5).
    Matching is case-sensitive, so ``"KHz"`` is rejected rather than read as ``kHz``.

    Raises:
        ValueError: If ``raw`` is not a known unit.
    """
    text = raw.strip()
    alias = _UNIT_ALIASES.get(text)
    if alias is not None:
        return alias
    try:
        return Unit(text)
    except ValueError:
        raise ValueError(f"Unknown unit: {raw!r}") from None


MAX_UNIT_LABEL_LENGTH: Final = 32
"""Longest custom unit label, in characters, that :func:`normalize_unit_label` accepts."""


def normalize_unit_label(raw: Unit | str) -> Unit | str:
    """Return the canonical ``Unit`` for a known unit, otherwise the custom label ``raw`` names.

    Surrounding spaces are removed, so an empty or blank label is :attr:`Unit.none`. A
    canonical value or a spelling :func:`parse_unit` accepts, such as ``"us"``, becomes its
    ``Unit`` member. Any other label, such as ``"mV"`` or ``"dBm"``, is returned as a plain
    string; QDash stores and displays it but never converts it.

    Raises:
        ValueError: If ``raw`` is not a string, holds a non-printable character anywhere,
            such as a tab, newline or line separator, spells a frequency or time unit in the
            wrong case (``"KHz"``), or is a custom label longer than
            ``MAX_UNIT_LABEL_LENGTH``.
    """
    if isinstance(raw, Unit):
        return raw
    if not isinstance(raw, str):
        # ValueError, not TypeError, so a Pydantic field reports it as a validation error.
        raise ValueError(f"A unit must be a string, got {raw!r}")  # noqa: TRY004
    # Checked before trimming, so a tab or newline cannot hide at either end. The ASCII
    # space is the only whitespace isprintable() accepts, and the only one trimmed below.
    if not raw.isprintable():
        raise ValueError(f"Unit {raw!r} contains a non-printable character")
    try:
        return parse_unit(raw)
    except ValueError:
        pass
    text = raw.strip()
    canonical = scaled_unit(text)
    if canonical is not None:
        # A miscased frequency or time unit, such as "KHz", is a typo, not a custom label.
        raise ValueError(f"Unit {raw!r} is not canonical; write {canonical.value!r}")
    if len(text) > MAX_UNIT_LABEL_LENGTH:
        raise ValueError(f"Unit {raw!r} is longer than {MAX_UNIT_LABEL_LENGTH} characters")
    return text


UnitLabel = Annotated[Unit | str, BeforeValidator(normalize_unit_label)]
"""A canonical :class:`Unit` or a custom unit label, normalized by :func:`normalize_unit_label`."""


def _as_unit(unit: Unit | str) -> Unit | None:
    if isinstance(unit, Unit):
        return unit
    try:
        return parse_unit(unit)
    except ValueError:
        return None


def is_frequency_unit(unit: Unit | str) -> bool:
    """Return whether ``unit`` is a frequency unit (Hz to GHz)."""
    return _as_unit(unit) in FREQUENCY_UNITS


def is_time_unit(unit: Unit | str) -> bool:
    """Return whether ``unit`` is a time unit (s to ns)."""
    return _as_unit(unit) in TIME_UNITS


def unit_family(unit: Unit | str) -> UnitFamily | None:
    """Return ``"frequency"`` or ``"time"`` for a unit in either family, otherwise ``None``."""
    if is_frequency_unit(unit):
        return "frequency"
    if is_time_unit(unit):
        return "time"
    return None


# Power-of-ten exponent of each unit relative to its family's base unit (Hz or s).
_DECIMAL_EXPONENTS: Final[dict[Unit, int]] = {
    Unit.Hz: 0,
    Unit.kHz: 3,
    Unit.MHz: 6,
    Unit.GHz: 9,
    Unit.s: 0,
    Unit.ms: -3,
    Unit.us: -6,
    Unit.ns: -9,
}


# Case-insensitive spellings of the frequency and time units, as params files may write them.
_SCALED_UNITS_BY_KEY: Final[dict[str, Unit]] = {
    **{unit.value.lower(): unit for unit in FREQUENCY_UNITS | TIME_UNITS},
    "us": Unit.us,
    "µs": Unit.us,
}


def require_finite_number(value: float) -> float:
    """Return ``value`` as a float.

    Raises:
        ValueError: If ``value`` is a bool, not a number, or not finite.
    """
    # bool is an int subclass; True must not convert as 1.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected a finite number, got {value!r}")  # noqa: TRY004 - invalid value; callers expect ValueError
    if not math.isfinite(value):
        raise ValueError(f"Expected a finite number, got {value!r}")
    return float(value)


def scaled_unit(unit: Unit | str) -> Unit | None:
    """Return the frequency or time unit ``unit`` names, matching case-insensitively.

    ``None`` means ``unit`` is neither a frequency nor a time unit.
    """
    return _SCALED_UNITS_BY_KEY.get(unit.strip().lower())


def _scaled(unit: Unit | str) -> Unit:
    parsed = unit if isinstance(unit, Unit) else parse_unit(unit)
    if parsed not in _DECIMAL_EXPONENTS:
        raise ValueError(f"Unit {unit!r} is not a frequency or time unit")
    return parsed


def convert_unit(value: float, from_unit: Unit | str, to_unit: Unit | str) -> float:
    """Convert ``value`` between two frequency units or two time units.

    The value is multiplied or divided by an exact power of ten, so it is rounded only
    once (25.5 μs is exactly 25500.0 ns).

    Raises:
        ValueError: If ``value`` is a bool or not a finite number, a unit is unknown or
            outside the frequency and time families, or the units are in different
            families.
    """
    number = require_finite_number(value)
    source, target = _scaled(from_unit), _scaled(to_unit)
    if unit_family(source) != unit_family(target):
        raise ValueError(f"Cannot convert {from_unit!r} to {to_unit!r}")
    shift = _DECIMAL_EXPONENTS[source] - _DECIMAL_EXPONENTS[target]
    # Powers of ten up to 1e22 are exact floats, so each branch rounds only once.
    if shift >= 0:
        return number * 10.0**shift
    return number / 10.0**-shift
