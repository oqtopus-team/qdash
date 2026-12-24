"""Validated run settings of CheckResonatorQubitMapping.

Every function reads run parameters through ``run_value``, which returns a
parameter's value or its declared default when a snapshot predates it, so the
settings are validated before anything is measured.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable

    RunValue = Callable[[str], Any]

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


def drive_powers(run_value: RunValue) -> np.ndarray:
    """Return the measured drive powers in dB, ascending and without duplicates.

    An explicit ``drive_power`` measures that single power instead of
    ``power_range``, as runs recorded before ``power_range`` existed did.
    """
    drive_power = run_value("drive_power")
    if drive_power is not None:
        name, raw = "drive_power", np.array([float(drive_power)])
    else:
        power_range = run_value("power_range")
        name = "power_range"
        raw = np.asarray([] if power_range is None else power_range, dtype=float).ravel()
    if raw.size == 0:
        raise ValueError(f"{name} must contain at least one drive power")
    if not np.all(np.isfinite(raw)) or np.any(raw > 0.0):
        raise ValueError(
            f"{name} must be finite and at most 0 dB (amplitude 1.0), got {raw.tolist()}"
        )
    return np.unique(raw)


def retry_powers(run_value: RunValue, powers: np.ndarray) -> list[float]:
    """Return the lower drive powers to retry, in order and not yet measured."""
    offsets = [float(offset) for offset in run_value("retry_lower_power_offsets_db") or []]
    if not all(math.isfinite(offset) and offset < 0.0 for offset in offsets):
        raise ValueError(f"retry_lower_power_offsets_db must be finite and negative, got {offsets}")
    retry: list[float] = []
    for offset in offsets:
        power = max(float(powers.min()) + offset, MIN_RETRY_DRIVE_POWER_DB)
        if not any(math.isclose(power, p, abs_tol=1e-6) for p in [*powers, *retry]):
            retry.append(power)
    return retry


def readout_power_retry_step(run_value: RunValue) -> float | None:
    """Return the readout power step of the column retry, or None when disabled."""
    value = run_value("readout_power_retry_step")
    step = None if value is None else float(value)
    if step is not None and (not math.isfinite(step) or step > 0.0):
        raise ValueError(f"readout_power_retry_step must be finite and at most 0, got {step}")
    return None if step == 0.0 else step


def validated_settings(run_value: RunValue) -> MappingSettings:
    """Validate every run setting the measurement and solver use."""
    step = readout_power_retry_step(run_value)
    powers = drive_powers(run_value)
    retry = retry_powers(run_value, powers)
    if run_value("drive_power") is not None:
        retry = []
    min_response_score = float(run_value("min_response_score"))
    if not math.isfinite(min_response_score) or min_response_score <= 0.0:
        raise ValueError(
            f"min_response_score must be finite and positive, got {min_response_score}"
        )
    min_margin_ratio = float(run_value("min_margin_ratio"))
    if not math.isfinite(min_margin_ratio) or min_margin_ratio < 1.0:
        raise ValueError(
            f"min_margin_ratio must be finite and at least 1.0, got {min_margin_ratio}"
        )
    window_width = float(run_value("window_width"))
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
