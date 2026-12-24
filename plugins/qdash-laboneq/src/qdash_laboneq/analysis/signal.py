"""Turn an acquired complex result into the real signal a fit reads.

The time-domain experiments of laboneq-applications acquire calibration traces of ``|g>`` and
``|e>`` after the sweep. :func:`excited_population` projects every point onto the line through
the two traces, which is the excited-state population (0 at ``|g>``, 1 at ``|e>``), as the
laboneq-applications ``calculate_qubit_population`` analysis does. Without calibration traces
the result is projected onto its principal axis instead, and resonator spectroscopy reads the
magnitude.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from qdash_laboneq.analysis.fitting import FitError, project_iq

if TYPE_CHECKING:
    from collections.abc import Mapping


def excited_population(data: np.ndarray, cal_traces: Mapping[str, complex]) -> np.ndarray:
    """Return the excited-state population of each point, from the ``g`` and ``e`` traces.

    Raises:
        FitError: If a point or trace is not finite, or the traces coincide.

    """
    values = np.asarray(data, dtype=np.complex128)
    ground, excited = cal_traces["g"], cal_traces["e"]
    if not (np.all(np.isfinite(values)) and np.isfinite(ground) and np.isfinite(excited)):
        raise FitError("IQ data contains NaN or infinite values")
    axis = excited - ground
    if abs(axis) == 0:
        raise FitError("The calibration traces of |g> and |e> coincide")
    return np.real((values - ground) * np.conj(axis)) / abs(axis) ** 2


def projected_signal(data: np.ndarray, cal_traces: Mapping[str, complex]) -> tuple[np.ndarray, str]:
    """Return the real signal to fit and its axis title.

    Raises:
        FitError: If the data cannot be projected.

    """
    if "g" in cal_traces and "e" in cal_traces:
        return excited_population(data, cal_traces), "Excited-state population"
    return project_iq(data), "Projected IQ signal (a.u.)"


def magnitude(data: np.ndarray) -> np.ndarray:
    """Return ``|IQ|`` of each point.

    Raises:
        FitError: If a point is not finite.

    """
    values = np.asarray(data, dtype=np.complex128)
    if not np.all(np.isfinite(values)):
        raise FitError("IQ data contains NaN or infinite values")
    return np.abs(values)
