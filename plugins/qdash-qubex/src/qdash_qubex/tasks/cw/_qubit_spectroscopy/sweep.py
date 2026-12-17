"""Drive sweep resolution and per-qubit batch inputs of CheckQubitSpectroscopy."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class SpectroscopyInputs:
    """One qubit's resolved calibration inputs for a multiplexed batch."""

    readout_frequency: float
    readout_amplitude: float
    window_min: float | None
    window_max: float | None


def snap_grid_index(index: float) -> float:
    """Absorb binary floating-point error in a grid index, keeping real offsets.

    ``4.8 / 0.005`` evaluates to 959.999..., which a bare floor would widen by
    one step, while ``4.805000001 / 0.005`` is a genuine offset above a grid
    point that must still ceil to the next step.
    """
    nearest = round(index)
    if math.isclose(index, nearest, rel_tol=1e-12, abs_tol=1e-12):
        return float(nearest)
    return index


def sweep_bounds(sweep_of: Callable[[], Any]) -> tuple[float, float] | None:
    """The first and last frequency of a sweep, or None when there is no usable one."""
    try:
        freq_range = sweep_of()
        if freq_range is None:
            return None
        sweep = np.asarray(freq_range, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    if sweep.size == 0:
        return None
    return float(sweep[0]), float(sweep[-1])


def auto_frequency_range(
    exp: Any, label: str, win_min: float | None, win_max: float | None
) -> tuple[float, float, float]:
    """The control box's default sweep, narrowed to the window snapped to its grid."""
    box = exp.ctx.experiment_system.get_control_box_for_qubit(label)
    box_start, box_stop, box_step = (float(v) for v in box.traits.default_control_frequency_range)

    resolved_range = (box_start, box_stop, box_step)
    if win_min is not None and win_max is not None and win_max > win_min and box_step > 0:
        start_index = math.floor(snap_grid_index(win_min / box_step))
        stop_index = math.ceil(snap_grid_index(win_max / box_step))
        snapped_start = round(start_index * box_step, 6)
        snapped_stop = round(stop_index * box_step, 6)
        if snapped_stop > snapped_start + box_step:
            resolved_range = (snapped_start, snapped_stop, box_step)
    return resolved_range
