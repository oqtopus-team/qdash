"""Evaluate Qibocal's fitted models so task figures can overlay them on the data.

Each function mirrors the model the Qibocal 0.2.7 protocol fits, with the parameters in the
order Qibocal stores in ``Results.fitted_parameters``. Frequencies are in Hz and times in ns.
Nothing here imports Qibocal.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np


def fitted_values(fitted: Any, count: int) -> list[float] | None:
    """Return ``fitted`` as ``count`` finite floats, or ``None`` when it is not."""
    if not isinstance(fitted, Sequence) or isinstance(fitted, str) or len(fitted) != count:
        return None
    try:
        values = [float(value) for value in fitted]
    except (TypeError, ValueError):
        return None
    return values if all(math.isfinite(value) for value in values) else None


def _lorentzian(frequency: np.ndarray, amplitude: float, center: float, sigma: float) -> np.ndarray:
    return (amplitude / np.pi) * (sigma / ((frequency - center) ** 2 + sigma**2))


def resonator_curve(fitted: Any, frequency: Any) -> np.ndarray | None:
    """``resonator_spectroscopy``: Lorentzian over a linear background.

    Parameters are ``[amplitude, center, sigma, offset, slope]``.
    """
    values = fitted_values(fitted, 5)
    if values is None or values[2] <= 0:
        return None
    amplitude, center, sigma, offset, slope = values
    x = np.asarray(frequency, dtype=float)
    return _lorentzian(x, amplitude, center, sigma) + offset + slope * x


def qubit_spectroscopy_curve(fitted: Any, frequency: Any) -> np.ndarray | None:
    """``qubit_spectroscopy``: Lorentzian over a constant offset.

    Parameters are ``[amplitude, center, sigma, offset]``.
    """
    values = fitted_values(fitted, 4)
    if values is None or values[2] <= 0:
        return None
    amplitude, center, sigma, offset = values
    return _lorentzian(np.asarray(frequency, dtype=float), amplitude, center, sigma) + offset


def rabi_amplitude_curve(fitted: Any, amplitude: Any) -> np.ndarray | None:
    """``rabi_amplitude_signal``: ``offset + amp * cos(2π x / period + phase)``.

    Parameters are ``[offset, amplitude, period, phase]``; Qibocal fits them to the first
    principal component of the IQ data.
    """
    values = fitted_values(fitted, 4)
    if values is None or values[2] <= 0:
        return None
    offset, scale, period, phase = values
    x = np.asarray(amplitude, dtype=float)
    return offset + scale * np.cos(2 * np.pi * x / period + phase)


def decay_curve(fitted: Any, waits_ns: Any) -> np.ndarray | None:
    """``t1_signal``: ``p0 - p1 * exp(-t / p2)``, in the signal's own units."""
    values = fitted_values(fitted, 3)
    if values is None or values[2] == 0:
        return None
    p0, p1, p2 = values
    return p0 - p1 * np.exp(-np.asarray(waits_ns, dtype=float) / p2)


def principal_component(i: Any, q: Any) -> np.ndarray:
    """Project IQ points on their first principal axis, centered, as Qibocal's PCA does."""
    points = np.column_stack([np.asarray(i, dtype=float), np.asarray(q, dtype=float)])
    centered = points - points.mean(axis=0)
    if not np.any(centered):
        return np.zeros(len(points))
    _, _, vt = np.linalg.svd(centered, full_matrices=False)
    return centered @ vt[0]


def match_sign(projection: np.ndarray, model: np.ndarray) -> np.ndarray:
    """Flip ``projection`` when it anticorrelates with ``model``.

    A principal axis has no intrinsic sign, and Qibocal's PCA may pick the other one.
    """
    if np.dot(projection - projection.mean(), model - model.mean()) < 0:
        return -projection
    return projection
