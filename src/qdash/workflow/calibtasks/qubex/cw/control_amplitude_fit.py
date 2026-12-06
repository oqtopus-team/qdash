"""Drive-amplitude retries and fit records shared by CheckControlAmplitude's run paths."""

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

MAX_COARSE_CONTROL_AMPLITUDE = 1.0
# Each side's share of the sweep used to fit the linear phase background; together
# the outer 20% of the sweep.
DETREND_EDGE_FRACTION = 0.1
# Retry amplitudes this close (relative) to one already measured are skipped.
AMPLITUDE_RTOL = 1e-3
# A fitted f0 this close to the sweep bounds is pinned by the fit bounds, not measured.
FIT_EDGE_MARGIN_GHZ = 0.003


@dataclass(frozen=True)
class AttemptFit:
    """One drive amplitude's measurement with the fit chosen for it."""

    control_amplitude: float
    method: Literal["raw", "detrended"]
    r2: float | None
    f0: float | None
    rabi_rate: float | None
    estimated_amplitude: float | None
    fig: Any
    accepted: bool
    reason: str

    def summary(self) -> dict[str, Any]:
        return {
            "control_amplitude": self.control_amplitude,
            "method": self.method,
            "r2": self.r2,
            "f0": self.f0,
            "rabi_rate": self.rabi_rate,
            "estimated_amplitude": self.estimated_amplitude,
            "accepted": self.accepted,
            "reason": self.reason,
        }


def finite(value: Any) -> float | None:
    """``value`` as a float when it is a finite number, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def retry_amplitudes(seed: float, offsets_db: list[float]) -> list[float]:
    """Drive amplitudes to try: the seed, then each dB offset from it, capped and deduplicated."""
    amplitudes: list[float] = [min(seed, MAX_COARSE_CONTROL_AMPLITUDE)]
    for offset in offsets_db:
        exponent = float(offset) / 20.0
        # Saturate in the log domain so a huge offset caps instead of overflowing 10**x.
        if seed <= 0.0:
            amplitude = amplitudes[0]
        elif exponent >= math.log10(MAX_COARSE_CONTROL_AMPLITUDE / seed):
            amplitude = MAX_COARSE_CONTROL_AMPLITUDE
        else:
            amplitude = seed * float(10.0**exponent)
        if not any(math.isclose(amplitude, tried, rel_tol=AMPLITUDE_RTOL) for tried in amplitudes):
            amplitudes.append(amplitude)
    return amplitudes


def detrended_phases(frequencies: np.ndarray, phases: np.ndarray) -> np.ndarray | None:
    """Phases minus a line fitted to the outer edges of the sweep, or None if too short."""
    count = frequencies.size
    edge = max(round(count * DETREND_EDGE_FRACTION), 2)
    if count != phases.size or 2 * edge >= count:
        return None
    index = np.r_[0:edge, count - edge : count]
    x = frequencies[index]
    y = phases[index]
    mask = np.isfinite(y)
    if np.count_nonzero(mask) < 2:
        return None
    slope, intercept = np.polyfit(x[mask], y[mask], 1)
    return phases - (slope * frequencies + intercept)


def rejection_reason(
    r2: float | None,
    f0: float | None,
    estimated_amplitude: float | None,
    sweep: np.ndarray,
    min_r2: float,
) -> str | None:
    """Why a fit fails the acceptance gate, or None when it passes."""
    if r2 is None:
        return "fit did not converge"
    if r2 < min_r2:
        return f"R²={r2:.3f} < {min_r2:g}"
    if f0 is None:
        return "f0 is not finite"
    if len(sweep) > 0 and (
        f0 - float(sweep[0]) < FIT_EDGE_MARGIN_GHZ or float(sweep[-1]) - f0 < FIT_EDGE_MARGIN_GHZ
    ):
        return f"f0={f0:.6f} GHz is within {FIT_EDGE_MARGIN_GHZ * 1e3:g} MHz of the sweep edge"
    if estimated_amplitude is None:
        return "estimated amplitude is not finite"
    return None
