"""Unit conversion between QDash storage units and Qibolab/Qibocal units.

QDash stores frequencies in GHz, pulse durations in ns, coherence times in μs, and
amplitudes in a.u. (see the QDash units convention). Qibolab and Qibocal use Hz for
frequencies, ns for durations and delays, and a.u. for amplitudes. Every conversion
happens here, at the backend boundary, so tasks never apply a bare factor.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

HZ_PER_GHZ: Final = 1e9
HZ_PER_MHZ: Final = 1e6
NS_PER_US: Final = 1e3


def ghz_to_hz(value: float) -> float:
    """Convert a QDash frequency in GHz to a Qibolab frequency in Hz."""
    return float(value) * HZ_PER_GHZ


def hz_to_ghz(value: float) -> float:
    """Convert a Qibolab frequency in Hz to a QDash frequency in GHz."""
    return float(value) / HZ_PER_GHZ


def hz_array_to_ghz(values: Any) -> np.ndarray:
    """Convert a sequence of Qibolab frequencies in Hz to GHz."""
    return np.asarray(values, dtype=float) / HZ_PER_GHZ


def mhz_to_hz(value: float) -> float:
    """Convert a QDash frequency span in MHz to Hz."""
    return float(value) * HZ_PER_MHZ


def ghz_range_to_hz(value: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert a ``(start, stop, step)`` sweep in GHz to Hz."""
    start, stop, step = value
    return ghz_to_hz(start), ghz_to_hz(stop), ghz_to_hz(step)


def ns_to_us(value: float) -> float:
    """Convert a Qibocal time in ns to a QDash coherence time in μs."""
    return float(value) / NS_PER_US


def us_to_ns(value: float) -> float:
    """Convert a QDash coherence time in μs to a Qibocal time in ns."""
    return float(value) * NS_PER_US


def _identity(value: float) -> float:
    return float(value)


# QDash parameter name -> converter from its QDash storage unit to the Qibolab unit.
QIBOLAB_CONVERTERS: Final[Mapping[str, Callable[[float], float]]] = {
    "readout_frequency": ghz_to_hz,
    "qubit_frequency": ghz_to_hz,
    "readout_amplitude": _identity,
    "pi_amplitude": _identity,
    "pi_duration": _identity,
}


def to_qibolab_parameters(parameters: Mapping[str, float]) -> dict[str, float]:
    """Return ``parameters`` keyed by QDash name, with values in Qibolab units.

    Raises:
        ValueError: If a name has no known Qibolab counterpart or a value is not finite.
        TypeError: If a value is not a number.

    """
    converted: dict[str, float] = {}
    for name, value in parameters.items():
        converter = QIBOLAB_CONVERTERS.get(name)
        if converter is None:
            supported = ", ".join(sorted(QIBOLAB_CONVERTERS))
            raise ValueError(
                f"Parameter {name!r} cannot be applied to a Qibolab platform; "
                f"supported parameters: {supported}"
            )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"Parameter {name!r} must be a number, got {value!r}")
        if not math.isfinite(value):
            raise ValueError(f"Parameter {name!r} must be finite, got {value!r}")
        converted[name] = converter(value)
    return converted
