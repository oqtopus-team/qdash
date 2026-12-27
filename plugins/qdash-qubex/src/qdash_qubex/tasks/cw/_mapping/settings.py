"""Validated run settings of CheckResonatorQubitMapping.

The task passes its typed run parameters, which read a parameter's declared default
when a snapshot predates it, so the settings are validated before anything is measured.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

MIN_RETRY_DRIVE_POWER_DB = -60.0


@dataclass(frozen=True)
class MappingSettings:
    """Validated drive powers and solver thresholds of one mapping run."""

    powers: np.ndarray
    retry_powers: list[float]
    """Lower drive powers to retry while crosstalk stays ambiguous; empty with ``drive_power``."""
    min_response_score: float
    min_margin_ratio: float
    window_width: float
    readout_power_retry_step: float | None
    """Readout power step of the column retry, or None when it is disabled."""

    @property
    def thresholds(self) -> tuple[float, float]:
        """``(min_response_score, min_margin_ratio)`` as the solver takes them."""
        return self.min_response_score, self.min_margin_ratio


def drive_powers(
    drive_power: float | None, power_range: Callable[[], Sequence[float]]
) -> np.ndarray:
    """Return the measured drive powers in dB, ascending and without duplicates.

    An explicit ``drive_power`` measures that single power instead of
    ``power_range``, as runs recorded before ``power_range`` existed did, so
    ``power_range`` is read only without one.
    """
    if drive_power is not None:
        name, raw = "drive_power", np.array([drive_power])
    else:
        name, raw = "power_range", np.asarray(power_range(), dtype=float).ravel()
    if not np.all(np.isfinite(raw)) or np.any(raw > 0.0):
        raise ValueError(
            f"{name} must be finite and at most 0 dB (amplitude 1.0), got {raw.tolist()}"
        )
    return np.unique(raw)


def retry_powers(offsets: Sequence[float], powers: np.ndarray) -> list[float]:
    """Return the lower drive powers to retry, in order and not yet measured."""
    if not all(math.isfinite(offset) and offset < 0.0 for offset in offsets):
        raise ValueError(f"retry_lower_power_offsets_db must be finite and negative, got {offsets}")
    retry: list[float] = []
    for offset in offsets:
        power = max(float(powers.min()) + offset, MIN_RETRY_DRIVE_POWER_DB)
        if not any(math.isclose(power, p, abs_tol=1e-6) for p in [*powers, *retry]):
            retry.append(power)
    return retry


def readout_power_retry_step(step: float | None) -> float | None:
    """Return the readout power step of the column retry, or None when disabled."""
    if step is not None and (not math.isfinite(step) or step > 0.0):
        raise ValueError(f"readout_power_retry_step must be finite and at most 0, got {step}")
    return None if step == 0.0 else step


def validated_settings(
    *,
    drive_power: float | None,
    power_range: Callable[[], Sequence[float]],
    retry_lower_power_offsets_db: Sequence[float],
    readout_power_retry_step_db: float | None,
    min_response_score: float,
    min_margin_ratio: float,
    window_width: float,
) -> MappingSettings:
    """Validate every run setting the measurement and solver use.

    ``power_range`` is called only when ``drive_power`` is blank.
    """
    step = readout_power_retry_step(readout_power_retry_step_db)
    powers = drive_powers(drive_power, power_range)
    retry = retry_powers(retry_lower_power_offsets_db, powers)
    if drive_power is not None:
        retry = []
    if not math.isfinite(min_response_score) or min_response_score <= 0.0:
        raise ValueError(
            f"min_response_score must be finite and positive, got {min_response_score}"
        )
    if not math.isfinite(min_margin_ratio) or min_margin_ratio < 1.0:
        raise ValueError(
            f"min_margin_ratio must be finite and at least 1.0, got {min_margin_ratio}"
        )
    if not math.isfinite(window_width) or window_width <= 0.0:
        raise ValueError(f"window_width must be finite and positive, got {window_width}")
    return MappingSettings(
        powers=powers,
        retry_powers=retry,
        min_response_score=min_response_score,
        min_margin_ratio=min_margin_ratio,
        window_width=window_width,
        readout_power_retry_step=step,
    )


def default_drive_sweep(exp: Any, label: str, step: float) -> tuple[float, float, float]:
    """The control box's default drive band at ``step``, extended up to its readout band."""
    system = exp.ctx.experiment_system
    box = system.get_control_box_for_qubit(label)
    start, stop, _default_step = box.traits.default_control_frequency_range
    effective_stop = float(stop)
    get_readout_box = getattr(system, "get_readout_box_for_qubit", None)
    if callable(get_readout_box):
        readout_box = get_readout_box(label)
        readout_start = float(readout_box.traits.default_readout_frequency_range[0])
        if math.isfinite(readout_start):
            effective_stop = max(effective_stop, readout_start)
    return float(start), effective_stop, step
