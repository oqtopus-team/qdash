"""Drive-amplitude retries and attempt fits shared by CheckControlAmplitude's run paths."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from qubex.analysis.fitting import fit_sqrt_lorentzian

MAX_COARSE_CONTROL_AMPLITUDE = 1.0
# Each side's share of the sweep used to fit the linear phase background; together
# the outer 20% of the sweep.
DETREND_EDGE_FRACTION = 0.1
# Retry amplitudes this close (relative) to one already measured are skipped.
AMPLITUDE_RTOL = 1e-3
# A fitted f0 this close to the sweep bounds is pinned by the fit bounds, not measured.
FIT_EDGE_MARGIN_GHZ = 0.003
# The detrended fit replaces the raw one only when it improves R² by more than this.
DETREND_MIN_R2_GAIN = 0.05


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


def _verdict(
    r2: float | None,
    f0: float | None,
    estimated_amplitude: float | None,
    sweep: np.ndarray,
    min_r2: float,
) -> dict[str, Any]:
    """The ``accepted`` and ``reason`` fields of an attempt fit."""
    reason = rejection_reason(r2, f0, estimated_amplitude, sweep, min_r2)
    return {"accepted": reason is None, "reason": reason or "passed"}


def detrended_fit(
    measured: Mapping[str, Any], amplitude: float, target_rabi_rate: float, label: str
) -> tuple[float, float | None, float | None, float | None, Any] | None:
    """Refit the unwrapped phase after removing a line fitted to the sweep edges.

    A sloped phase background tilts the raw sqrt-Lorentzian fit; removing it
    recovers resonances the raw fit misses. Returns ``(r2, f0, rabi_rate,
    estimated_amplitude, figure)``, or None without raw sweep data or a fit.
    """
    frequencies = measured.get("frequency_range")
    phases = measured.get("phases")
    if frequencies is None or phases is None:
        return None
    x = np.asarray(frequencies, dtype=float).ravel()
    y = np.asarray(phases, dtype=float).ravel()
    corrected = detrended_phases(x, y)
    if corrected is None:
        return None
    try:
        fit = fit_sqrt_lorentzian(
            x, corrected, plot=False, target=label, title="Qubit resonance fit (detrended)"
        )
    except (RuntimeError, ValueError):
        return None
    r2 = finite(fit.get("r2"))
    if r2 is None:
        return None
    rabi_rate = finite(fit.get("Omega"))
    estimated = (
        target_rabi_rate / rabi_rate * amplitude
        if rabi_rate is not None and rabi_rate > 0.0
        else None
    )
    return r2, finite(fit.get("f0")), rabi_rate, finite(estimated), fit.figure


def evaluate_attempt(
    measured: Mapping[str, Any],
    amplitude: float,
    sweep: np.ndarray,
    target_rabi_rate: float,
    min_r2: float,
    label: str,
) -> AttemptFit:
    """Pick the raw or edge-detrended fit of one measurement and gate it.

    A fit that passes the gate always wins over one that fails it, so a
    better-R² detrended fit pinned at the sweep edge never replaces a passing
    raw fit. Between two passing or two failing fits, the detrended one wins
    only when it improves R² by at least ``DETREND_MIN_R2_GAIN``.
    """
    raw_r2 = finite(measured.get("r2"))
    raw_f0 = finite(measured.get("f0"))
    raw_estimated = finite(measured.get("estimated_amplitude"))
    raw = AttemptFit(
        control_amplitude=amplitude,
        method="raw",
        r2=raw_r2,
        f0=raw_f0,
        rabi_rate=finite(measured.get("rabi_rate")),
        estimated_amplitude=raw_estimated,
        fig=measured.get("fig"),
        **_verdict(raw_r2, raw_f0, raw_estimated, sweep, min_r2),
    )

    detrended = detrended_fit(measured, amplitude, target_rabi_rate, label)
    if detrended is None:
        return raw
    d_r2, d_f0, d_rabi, d_estimated, d_fig = detrended
    candidate = AttemptFit(
        control_amplitude=amplitude,
        method="detrended",
        r2=d_r2,
        f0=d_f0,
        rabi_rate=d_rabi,
        estimated_amplitude=d_estimated,
        fig=d_fig if d_fig is not None else raw.fig,
        **_verdict(d_r2, d_f0, d_estimated, sweep, min_r2),
    )
    if candidate.accepted != raw.accepted:
        return candidate if candidate.accepted else raw
    if raw.r2 is None or d_r2 >= raw.r2 + DETREND_MIN_R2_GAIN:
        return candidate
    return raw


def describe_attempt(label: str, fit: AttemptFit) -> str:
    """Log text of one attempt: its amplitude, chosen fit and verdict."""
    r2 = "n/a" if fit.r2 is None else f"{fit.r2:.3f}"
    verdict = "accepted" if fit.accepted else "rejected"
    return (
        f"CheckControlAmplitude attempt for {label}: "
        f"control_amplitude={fit.control_amplitude:.6g}, method={fit.method}, "
        f"R²={r2}, {verdict} ({fit.reason})"
    )
