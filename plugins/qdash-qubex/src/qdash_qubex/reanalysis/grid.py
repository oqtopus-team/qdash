"""Heatmap grid edits a spectroscopy reanalysis makes before it re-runs the estimator."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from qdash.plugin_sdk import ReanalysisInputError

if TYPE_CHECKING:
    import numpy.typing as npt
    import plotly.graph_objs as go

    Grid = tuple[npt.NDArray[np.float64], npt.NDArray[np.float64], npt.NDArray[np.float64]]

MIN_ANALYSIS_POINTS = 2
FREQUENCY_WINDOW_ERROR = "Frequency window leaves fewer than 2 frequency points to analyze."
# Window edges given in GHz match grid points within 1 Hz, despite float rounding.
FREQUENCY_WINDOW_TOLERANCE_GHZ = 1e-9


def heatmap_grid(fig: go.Figure) -> Grid:
    """The first trace's x, y, and z as float arrays, with z shaped (len(y), len(x))."""
    trace = fig.data[0]
    xs = np.asarray(trace.x, dtype=np.float64)
    ys = np.asarray(trace.y, dtype=np.float64)
    zs = np.asarray(trace.z, dtype=np.float64)
    if xs.ndim != 1 or ys.ndim != 1 or zs.shape != (len(ys), len(xs)):
        raise ValueError(
            f"heatmap z has shape {zs.shape}; expected (len(y), len(x)) = {(len(ys), len(xs))}"
        )
    return xs, ys, zs


def with_grid(
    fig: go.Figure,
    xs: npt.NDArray[np.float64],
    ys: npt.NDArray[np.float64],
    zs: npt.NDArray[np.float64],
) -> go.Figure:
    """A copy of ``fig`` whose first trace holds the given grid."""
    import plotly.graph_objects as pgo

    result = pgo.Figure(fig)
    result.data[0].update(x=xs.tolist(), y=ys.tolist(), z=zs.tolist())
    # A fixed axis range would show the dropped part of the sweep as empty space.
    if result.layout.xaxis.range is not None:
        result.layout.xaxis.range = [float(xs.min()), float(xs.max())]
    if result.layout.yaxis.range is not None:
        result.layout.yaxis.range = [float(ys.min()), float(ys.max())]
    return result


def apply_frequency_window(
    fig: go.Figure, frequency_min: float | None, frequency_max: float | None
) -> go.Figure:
    """Keep only the heatmap columns whose frequency lies in the window (inclusive).

    Returns ``fig`` itself when no window is given.

    Raises:
        ReanalysisInputError: Fewer than two columns remain.
    """
    if frequency_min is None and frequency_max is None:
        return fig
    xs, ys, zs = heatmap_grid(fig)
    keep = np.ones(len(xs), dtype=bool)
    if frequency_min is not None:
        keep &= xs >= frequency_min - FREQUENCY_WINDOW_TOLERANCE_GHZ
    if frequency_max is not None:
        keep &= xs <= frequency_max + FREQUENCY_WINDOW_TOLERANCE_GHZ
    if int(keep.sum()) < MIN_ANALYSIS_POINTS:
        raise ReanalysisInputError(FREQUENCY_WINDOW_ERROR)
    return with_grid(fig, xs[keep], ys, zs[:, keep])


def drop_rows_from_top_power(fig: go.Figure, top_power: float) -> go.Figure:
    """Drop the power rows at or above ``top_power``, as a retry trim does.

    The qubit estimator measures peak heights from ``top_power`` and requires it to
    exceed every analyzed row. A ``top_power`` inside the sweep therefore drops the
    rows at or above it, leaving ``top_power`` as their ceiling. Returns ``fig``
    itself when no row is dropped.

    Raises:
        ReanalysisInputError: Fewer than two rows remain.
    """
    xs, ys, zs = heatmap_grid(fig)
    keep = ys < top_power
    if bool(keep.all()):
        return fig
    if int(keep.sum()) < MIN_ANALYSIS_POINTS:
        raise ReanalysisInputError(
            f"top_power {top_power:g} dB leaves fewer than 2 power rows to analyze; "
            f"the sweep's rows span {float(ys.min()):g} to {float(ys.max()):g} dB."
        )
    return with_grid(fig, xs, ys[keep], zs[keep])
