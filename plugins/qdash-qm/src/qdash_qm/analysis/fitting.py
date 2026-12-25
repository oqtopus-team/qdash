"""NumPy-only fits for the ``qm`` tasks, with R² and standard errors.

The curve fits are re-exported from ``qdash.plugin_sdk.fitting``. :func:`classify_iq_blobs`
is the single-shot readout discriminator, a linear threshold along the line through the two
state means.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from qdash.plugin_sdk.fitting import (
    FitError,
    FitResult,
    fit_cosine_rabi,
    fit_damped_cosine,
    fit_exponential_decay,
    fit_lorentzian,
    project_iq,
)

__all__ = [
    "FitError",
    "FitResult",
    "IQClassification",
    "classify_iq_blobs",
    "fit_cosine_rabi",
    "fit_damped_cosine",
    "fit_exponential_decay",
    "fit_lorentzian",
    "project_iq",
]


@dataclass(frozen=True, eq=False)
class IQClassification:
    """A linear single-shot discriminator between ``|0⟩`` and ``|1⟩``.

    Attributes:
        axis: Unit vector, as ``I + 1j * Q``, from the ``|0⟩`` mean to the ``|1⟩`` mean.
        threshold: Position along ``axis`` above which a shot is assigned ``|1⟩``.
        mean_0: Mean IQ of the shots prepared in ``|0⟩``.
        mean_1: Mean IQ of the shots prepared in ``|1⟩``.
        confusion: ``[[p(0|0), p(1|0)], [p(0|1), p(1|1)]]``; rows are the prepared state,
            columns the assigned one.
        snr: Distance between the projected means over their pooled standard deviation;
            infinite when both states project without spread.
        projected_0: Each ``|0⟩`` shot projected onto ``axis``.
        projected_1: Each ``|1⟩`` shot projected onto ``axis``.

    """

    axis: complex
    threshold: float
    mean_0: complex
    mean_1: complex
    confusion: np.ndarray
    snr: float
    projected_0: np.ndarray
    projected_1: np.ndarray

    @property
    def fidelity_0(self) -> float:
        """Probability that a ``|0⟩`` shot is assigned ``|0⟩``."""
        return float(self.confusion[0, 0])

    @property
    def fidelity_1(self) -> float:
        """Probability that a ``|1⟩`` shot is assigned ``|1⟩``."""
        return float(self.confusion[1, 1])

    @property
    def average_fidelity(self) -> float:
        """The assignment fidelity ``(p(0|0) + p(1|1)) / 2``."""
        return (self.fidelity_0 + self.fidelity_1) / 2


def classify_iq_blobs(iq_0: np.ndarray, iq_1: np.ndarray) -> IQClassification:
    """Find the threshold along the line through the state means that maximizes fidelity.

    Every midpoint between neighboring projected shots is a candidate, so the threshold is
    the exact optimum for these shots.

    Raises:
        FitError: If a state has fewer than two shots, a shot is not finite, or the two
            means coincide.

    """
    shots_0 = np.asarray(iq_0, dtype=np.complex128).ravel()
    shots_1 = np.asarray(iq_1, dtype=np.complex128).ravel()
    if shots_0.size < 2 or shots_1.size < 2:
        raise FitError("Need at least two shots of each state")
    if not (np.all(np.isfinite(shots_0)) and np.all(np.isfinite(shots_1))):
        raise FitError("IQ shots contain NaN or infinite values")
    mean_0, mean_1 = complex(shots_0.mean()), complex(shots_1.mean())
    separation = abs(mean_1 - mean_0)
    if separation == 0:
        raise FitError("The |0⟩ and |1⟩ means coincide; the states cannot be told apart")
    axis = (mean_1 - mean_0) / separation
    projected_0 = (shots_0 * np.conj(axis)).real
    projected_1 = (shots_1 * np.conj(axis)).real
    edges = np.sort(np.concatenate([projected_0, projected_1]))
    candidates = np.concatenate([[edges[0] - 1], (edges[1:] + edges[:-1]) / 2, [edges[-1] + 1]])
    p00 = np.searchsorted(np.sort(projected_0), candidates, side="right") / projected_0.size
    p11 = 1 - np.searchsorted(np.sort(projected_1), candidates, side="right") / projected_1.size
    best = int(np.argmax(p00 + p11))
    f0, f1 = float(p00[best]), float(p11[best])
    pooled = math.sqrt((float(projected_0.var(ddof=1)) + float(projected_1.var(ddof=1))) / 2)
    spread = float(projected_1.mean() - projected_0.mean())
    return IQClassification(
        axis=complex(axis),
        threshold=float(candidates[best]),
        mean_0=mean_0,
        mean_1=mean_1,
        confusion=np.array([[f0, 1 - f0], [1 - f1, f1]]),
        snr=abs(spread) / pooled if pooled > 0 else math.inf,
        projected_0=projected_0,
        projected_1=projected_1,
    )
