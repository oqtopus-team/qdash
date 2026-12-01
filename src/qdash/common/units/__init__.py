"""Canonical QDash units and conversions between them.

Every :class:`Unit` member is also a module constant, so ``units.GHz`` (after
``from qdash.common import units``) and ``Unit.GHz`` name the same member.
"""

from qdash.common.units.convert import (
    convert_param_value_for_yaml,
    convert_unit,
    pint_unit_name,
    to_qubex_base,
    ureg,
)
from qdash.common.units.types import (
    FREQUENCY_UNITS,
    TIME_UNITS,
    Unit,
    UnitFamily,
    is_frequency_unit,
    is_time_unit,
    parse_unit,
    unit_family,
)

Hz = Unit.Hz
kHz = Unit.kHz
MHz = Unit.MHz
GHz = Unit.GHz
s = Unit.s
ms = Unit.ms
us = Unit.us
ns = Unit.ns
au = Unit.au
percent = Unit.percent
dB = Unit.dB
rad = Unit.rad
MHz_per_au = Unit.MHz_per_au
ndelay = Unit.ndelay
word = Unit.word
samples = Unit.samples
none = Unit.none

__all__ = [
    "FREQUENCY_UNITS",
    "TIME_UNITS",
    "GHz",
    "Hz",
    "MHz",
    "MHz_per_au",
    "Unit",
    "UnitFamily",
    "au",
    "convert_param_value_for_yaml",
    "convert_unit",
    "dB",
    "is_frequency_unit",
    "is_time_unit",
    "kHz",
    "ms",
    "ndelay",
    "none",
    "ns",
    "parse_unit",
    "percent",
    "pint_unit_name",
    "rad",
    "s",
    "samples",
    "to_qubex_base",
    "unit_family",
    "ureg",
    "us",
    "word",
]
