"""NumPy-only fits for the ``laboneq`` tasks, re-exported from ``qdash.plugin_sdk.fitting``.

The models are those of the laboneq-applications analyses of the same experiments, so the
fitted quantities mean the same thing.
"""

from __future__ import annotations

from qdash.plugin_sdk.fitting import (
    FitError,
    FitResult,
    fit_cosine_rabi,
    fit_damped_cosine,
    fit_exponential_decay,
    fit_lorentzian,
    oscillation_frequency_range,
    project_iq,
)

__all__ = [
    "FitError",
    "FitResult",
    "fit_cosine_rabi",
    "fit_damped_cosine",
    "fit_exponential_decay",
    "fit_lorentzian",
    "oscillation_frequency_range",
    "project_iq",
]
