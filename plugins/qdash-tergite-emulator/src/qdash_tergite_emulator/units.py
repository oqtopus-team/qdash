"""Unit conversion between QDash storage units and Tergite Tuner device-state units.

QDash stores frequencies in GHz, pulse durations in ns, coherence times in μs, and amplitudes
in a.u. (see the QDash units convention). Tergite Tuner keeps frequencies in Hz and pulse
durations in s, but its T1 analysis already reports ``t1_time`` in μs, and amplitudes are in
a.u. Every conversion happens here, at the backend boundary, so tasks never apply a bare factor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

HZ_PER_GHZ: Final = 1e9
HZ_PER_MHZ: Final = 1e6
NS_PER_S: Final = 1e9
US_PER_S: Final = 1e6


def require_finite(name: str, value: Any) -> float:
    """Return ``value`` as a float, refusing bools, non-numbers, NaN, and infinity.

    Converters check their result as well as their input, so a conversion that overflows
    (``1e308`` GHz in Hz) is refused instead of returning infinity.

    Raises:
        TypeError: If ``value`` is a bool or not a real number.
        ValueError: If ``value`` is NaN or infinite.

    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


def ghz_to_hz(value: float) -> float:
    """Convert a QDash frequency in GHz to a Tergite frequency in Hz."""
    return require_finite("frequency in Hz", require_finite("frequency", value) * HZ_PER_GHZ)


def hz_to_ghz(value: float) -> float:
    """Convert a Tergite frequency in Hz to a QDash frequency in GHz."""
    return require_finite("frequency in GHz", require_finite("frequency", value) / HZ_PER_GHZ)


def ns_to_s(value: float) -> float:
    """Convert a QDash pulse duration in ns to a Tergite duration in s."""
    return require_finite("duration in s", require_finite("duration", value) / NS_PER_S)


def s_to_ns(value: float) -> float:
    """Convert a Tergite pulse duration in s to a QDash duration in ns."""
    return require_finite("duration in ns", require_finite("duration", value) * NS_PER_S)


def identity(value: float) -> float:
    """Return a value whose QDash and Tergite units agree (a.u., or T1 in μs)."""
    return require_finite("value", value)


@dataclass(frozen=True)
class TergiteField:
    """Where a QDash parameter lives in the Tergite device state, and how its unit converts.

    Attributes:
        path: Colon-separated path in a transmon's Tergite record, such as ``rxy:amp180``.
        to_tergite: Converter from the QDash storage unit to the Tergite unit.
        from_tergite: Converter from the Tergite unit to the QDash storage unit.

    """

    path: str
    to_tergite: Callable[[float], float]
    from_tergite: Callable[[float], float]


# QDash parameter name -> its Tergite transmon field.
TERGITE_FIELDS: Final[Mapping[str, TergiteField]] = {
    "readout_frequency": TergiteField("clock_freqs:readout", ghz_to_hz, hz_to_ghz),
    "qubit_frequency": TergiteField("clock_freqs:f01", ghz_to_hz, hz_to_ghz),
    "pi_amplitude": TergiteField("rxy:amp180", identity, identity),
    "pi_duration": TergiteField("rxy:duration", ns_to_s, s_to_ns),
    # Tergite's T1 analysis stores t1_time in μs, the QDash unit, so there is no factor.
    "t1": TergiteField("t1_time", identity, identity),
}


def tergite_field(name: str) -> TergiteField:
    """Return the Tergite field of QDash parameter ``name``.

    Raises:
        ValueError: If the parameter has no Tergite counterpart.

    """
    field = TERGITE_FIELDS.get(name)
    if field is None:
        supported = ", ".join(sorted(TERGITE_FIELDS))
        raise ValueError(
            f"Parameter {name!r} has no Tergite Tuner counterpart; supported parameters: "
            f"{supported}"
        )
    return field


def to_tergite_state(parameters: Mapping[str, float]) -> dict[str, float]:
    """Return QDash ``parameters`` as Tergite transmon fields, keyed by path, in Tergite units.

    Raises:
        ValueError: If a name has no Tergite counterpart or a value is not finite.
        TypeError: If a value is a bool or not a number.

    """
    converted: dict[str, float] = {}
    for name, value in parameters.items():
        field = tergite_field(name)
        require_finite(f"Parameter {name!r}", value)
        converted[field.path] = field.to_tergite(value)
    return converted


# Tergite sweep name -> (unit shown on figures, factor from the Tergite unit to that unit).
SWEEP_DISPLAY_UNITS: Final[Mapping[str, tuple[str, float]]] = {
    "ro_frequencies": ("GHz", 1 / HZ_PER_GHZ),
    "spec_frequencies": ("GHz", 1 / HZ_PER_GHZ),
    "spec_pulse_amplitudes": ("a.u.", 1.0),
    "mw_amplitudes": ("a.u.", 1.0),
    "ramsey_delays": ("μs", US_PER_S),
    "artificial_detunings": ("MHz", 1 / HZ_PER_MHZ),
    "delays": ("μs", US_PER_S),
}


def sweep_in_display_unit(name: str, values: Any) -> tuple[np.ndarray, str]:
    """Return Tergite sweep ``name``'s ``values`` in the unit figures show, and that unit.

    A sweep without a known unit, such as ``T1_repetitions``, is returned unchanged with an
    empty unit.
    """
    unit, factor = SWEEP_DISPLAY_UNITS.get(name, ("", 1.0))
    return np.asarray(values, dtype=float) * factor, unit


def from_tergite_value(name: str, value: Any) -> float:
    """Return the Tergite value of QDash parameter ``name`` in its QDash storage unit.

    Raises:
        ValueError: If the parameter has no Tergite counterpart or the value is not finite.
        TypeError: If the value is a bool or not a number.

    """
    field = tergite_field(name)
    return field.from_tergite(require_finite(f"Tergite {field.path}", value))
