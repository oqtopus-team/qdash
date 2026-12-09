"""Phase-trace extraction from qubit spectroscopy results for resonator mapping."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np


def _as_phase(values: Any) -> np.ndarray:
    """Return phases in rad; complex IQ signals are converted with ``np.angle``."""
    array = np.asarray(values)
    if np.iscomplexobj(array):
        return np.asarray(np.angle(array), dtype=float)
    return np.asarray(array, dtype=float)


def extract_phase_traces(result: Any, expected_powers: int) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(frequencies, phases)`` with phases shaped ``(expected_powers, n_freqs)``.

    ``qubit_spectroscopy`` returns ``data`` with shape ``(n_powers, n_freqs)``.
    A 1D trace is read as a single power row. Complex traces are read as IQ
    signals and converted to phase rather than dropping their imaginary part.
    """
    data = getattr(result, "data", result)
    if not isinstance(data, Mapping):
        raise TypeError("qubit_spectroscopy returned no data mapping")
    frequencies = np.asarray(data["frequency_range"], dtype=float).ravel()
    if "data" in data:
        phases = np.atleast_2d(_as_phase(data["data"]))
    elif "phases" in data:
        phases = np.atleast_2d(_as_phase(data["phases"]))
    else:
        raise ValueError("qubit_spectroscopy result has no phase data")
    if phases.shape != (expected_powers, frequencies.size):
        raise ValueError(
            f"qubit_spectroscopy returned phases of shape {phases.shape}, expected "
            f"({expected_powers}, {frequencies.size})"
        )
    return frequencies, phases
