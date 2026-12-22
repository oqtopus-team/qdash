"""Validation helpers for qubex calibration tasks."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from qubex import Experiment

DEFAULT_RABI_R2_THRESHOLD = 0.6

_COUNT_WORDS = {2: "two"}


def require_ef_configuration(exp: Experiment, label: str) -> None:
    """Require actual GE and EF targets, not legacy aliases."""
    try:
        exp.targets[exp.ctx.resolve_ge_label(label)]
        exp.targets[exp.ctx.resolve_ef_label(label)]
    except (KeyError, ValueError) as exc:
        raise ValueError(
            f"GE/EF targets are not configured for {label}. Start the session with an "
            "EF-capable configuration_mode, or run ConfigureEF in the same session, before "
            "running an EF-dependent task."
        ) from exc


def require_fh_configuration(exp: Experiment, label: str) -> None:
    """Require actual GE, EF, and FH targets for an FH-dependent task."""
    try:
        exp.targets[exp.ctx.resolve_ge_label(label)]
        exp.targets[exp.ctx.resolve_ef_label(label)]
        exp.targets[exp.ctx.resolve_fh_label(label)]
    except (KeyError, ValueError) as exc:
        raise ValueError(
            f"GE/EF/FH targets are not configured for {label}. Start the session with "
            "configuration_mode='ge-ef-fh', or run ConfigureEF with that mode in the same "
            "session, before running an FH-dependent task."
        ) from exc


def finite_value_error(
    value: Any, name: str, *, minimum: float | None = None, maximum: float | None = None
) -> str | None:
    if value is None:
        return f"{name} is missing"
    # bool is an int subclass, so float(True) would otherwise pass as 1.0.
    if isinstance(value, (bool, np.bool_)):
        return f"{name} is not numeric: {value}"
    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return f"{name} is not numeric: {value}"
    if not math.isfinite(numeric_value):
        return f"{name} is non-finite: {value}"
    if minimum is not None and numeric_value < minimum:
        return f"{name} is below minimum {minimum}: {value}"
    if maximum is not None and numeric_value > maximum:
        return f"{name} is above maximum {maximum}: {value}"
    return None


def first_validation_error(*errors: str | None) -> str | None:
    return next((error for error in errors if error is not None), None)


def validate_shots_interval(
    shots: Any, interval: Any, *, minimum_shots: int = 1
) -> tuple[int, float]:
    """Return ``(shots, interval)`` for Qubex, rejecting too few shots or a bad interval.

    ``shots`` must be at least ``minimum_shots`` and ``interval`` (ns) finite and positive.
    """
    n_shots = int(shots)
    shot_interval = float(interval)
    if n_shots < minimum_shots:
        if minimum_shots <= 1:
            raise ValueError("shots must be positive")
        raise ValueError(
            f"shots must be at least {_COUNT_WORDS.get(minimum_shots, str(minimum_shots))}"
        )
    if not math.isfinite(shot_interval) or shot_interval <= 0:
        raise ValueError("interval must be finite and positive")
    return n_shots, shot_interval


def require_mapping(value: Any, name: str, *, owner: str) -> Mapping[str, Any]:
    """Return ``value`` if it is a mapping; otherwise raise ``TypeError`` naming the field.

    ``owner`` names the result in the message, as in ``"CPMG result field 'data'"``.
    """
    if not isinstance(value, Mapping):
        raise TypeError(f"{owner} result field {name!r} must be a mapping")
    return value
