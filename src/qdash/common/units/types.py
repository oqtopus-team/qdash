"""Canonical unit labels used by QDash task specs, metrics, and stored parameters.

A :class:`Unit` value is the exact string QDash stores in the database, the task catalog,
and the configuration files. Because ``Unit`` is a ``StrEnum``, a Pydantic field typed as
``Unit`` accepts exactly these strings and serializes back to them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal

UnitFamily = Literal["frequency", "time"]


class Unit(StrEnum):
    """A canonical QDash unit label."""

    Hz = "Hz"
    kHz = "kHz"  # noqa: N815 - canonical SI unit spelling
    MHz = "MHz"
    GHz = "GHz"
    s = "s"
    ms = "ms"
    # QDash writes microseconds with Greek mu (U+03BC). Qubex params files use "us" or
    # the micro sign (U+00B5) instead; see ``convert_param_value_for_yaml``.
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
