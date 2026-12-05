"""Inline spectroscopy figures and the heatmap grid edits a reanalysis makes.

A caller's figure JSON is never handed to Plotly as is: rendering a figure can fetch the
resources it names (``layout.images``, templates), so only the numeric heatmap and a few
plain-text labels are validated and copied into a fresh figure.
"""

from __future__ import annotations

import math
import re
from functools import cache
from itertools import pairwise
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

import numpy as np
from fastapi import HTTPException

from qdash.common.visualization.figure_metadata import FIGURE_ROLE_META_KEY

if TYPE_CHECKING:
    from collections.abc import Mapping

    import numpy.typing as npt
    import plotly.graph_objs as go

    Grid = tuple[npt.NDArray[np.float64], npt.NDArray[np.float64], npt.NDArray[np.float64]]

RAW_FIGURE_ROLE = "raw"
MARKED_FIGURE_ROLE = "marked"

MIN_ANALYSIS_POINTS = 2
FREQUENCY_WINDOW_ERROR = "Frequency window leaves fewer than 2 frequency points to analyze."
# Window edges given in GHz match grid points within 1 Hz, despite float rounding.
FREQUENCY_WINDOW_TOLERANCE_GHZ = 1e-9

MAX_INLINE_LABEL_CHARS = 200
_INLINE_SIZE_RANGE = (100, 4000)
_TAG = re.compile(r"<[^>]*>")


class _TitleText(TypedDict):
    text: str


class _LabeledTitle(TypedDict):
    title: _TitleText


class InlineHeatmap(TypedDict):
    """The validated heatmap trace copied from a caller's figure."""

    x: list[float]
    y: list[float]
    z: list[list[float]]
    colorscale: NotRequired[str]
    colorbar: NotRequired[_LabeledTitle]


class InlineLayout(TypedDict, total=False):
    """The plain-text labels and bounded sizes copied from a caller's layout."""

    title: _TitleText
    xaxis: _LabeledTitle
    yaxis: _LabeledTitle
    width: int
    height: int


def inline_error(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=f"Invalid inline figure: {detail}")


def _is_finite_real(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # A JSON integer beyond the float range, such as 10**309.
        return False


@cache
def _named_colorscales() -> frozenset[str]:
    """Plotly's named colorscales, lower case, each also reversed with the ``_r`` suffix."""
    import plotly.colors

    names = [name.lower() for name in plotly.colors.named_colorscales()]
    return frozenset([*names, *(f"{name}_r" for name in names)])


def _finite_axis(trace: Mapping[str, Any], name: str) -> list[float]:
    values = trace.get(name)
    if isinstance(values, dict) and "bdata" in values:
        raise inline_error(f"{name} uses a typed array (bdata); send a plain list of numbers.")
    if not isinstance(values, (list, tuple)):
        raise inline_error(f"the heatmap's {name} must be a list of numbers.")
    if len(values) < 2:
        raise inline_error(f"the heatmap's {name} needs at least 2 values.")
    if not all(_is_finite_real(value) for value in values):
        raise inline_error(f"the heatmap's {name} must contain only finite numbers.")
    return [float(value) for value in values]


def _finite_grid(trace: Mapping[str, Any], rows: int, columns: int) -> list[list[float]]:
    values = trace.get("z")
    if isinstance(values, dict) and "bdata" in values:
        raise inline_error("z uses a typed array (bdata); send a plain list of rows.")
    if not isinstance(values, (list, tuple)) or len(values) != rows:
        raise inline_error("the heatmap's z must be a list with one row per y value.")
    grid: list[list[float]] = []
    for row in values:
        if not isinstance(row, (list, tuple)) or len(row) != columns:
            raise inline_error("each row of the heatmap's z must have one value per x value.")
        if not all(_is_finite_real(value) for value in row):
            raise inline_error("the heatmap's z must contain only finite numbers.")
        grid.append([float(value) for value in row])
    return grid


def _plain_label(value: object) -> str | None:
    """A title's plain text, without markup, or None."""
    text = value.get("text") if isinstance(value, dict) else value
    if not isinstance(text, str):
        return None
    return _TAG.sub("", text)[:MAX_INLINE_LABEL_CHARS] or None


def _labeled(value: object) -> _LabeledTitle | None:
    """``{"title": {"text": ...}}`` of a settings dict's plain-text title, or None."""
    label = _plain_label(value.get("title")) if isinstance(value, dict) else None
    return {"title": {"text": label}} if label is not None else None


def _bounded_size(value: object) -> int | None:
    low, high = _INLINE_SIZE_RANGE
    if _is_finite_real(value) and isinstance(value, (int, float)) and low <= value <= high:
        return int(value)
    return None


def _inline_heatmap(trace: Mapping[str, Any]) -> InlineHeatmap:
    xs = _finite_axis(trace, "x")
    ys = _finite_axis(trace, "y")
    zs = _finite_grid(trace, rows=len(ys), columns=len(xs))
    # The resonator assignment order runs in increasing frequency; analyze a descending
    # sweep as the same sweep in increasing order.
    if all(a > b for a, b in pairwise(xs)):
        xs = xs[::-1]
        zs = [row[::-1] for row in zs]
    heatmap: InlineHeatmap = {"x": xs, "y": ys, "z": zs}
    colorscale = trace.get("colorscale")
    if isinstance(colorscale, str) and colorscale.lower() in _named_colorscales():
        heatmap["colorscale"] = colorscale
    colorbar = _labeled(trace.get("colorbar"))
    if colorbar is not None:
        heatmap["colorbar"] = colorbar
    return heatmap


def _inline_layout(layout: Mapping[str, Any]) -> InlineLayout:
    safe_layout: InlineLayout = {}
    title = _plain_label(layout.get("title"))
    if title is not None:
        safe_layout["title"] = {"text": title}
    xaxis = _labeled(layout.get("xaxis"))
    if xaxis is not None:
        safe_layout["xaxis"] = xaxis
    yaxis = _labeled(layout.get("yaxis"))
    if yaxis is not None:
        safe_layout["yaxis"] = yaxis
    width = _bounded_size(layout.get("width"))
    if width is not None:
        safe_layout["width"] = width
    height = _bounded_size(layout.get("height"))
    if height is not None:
        safe_layout["height"] = height
    return safe_layout


def build_inline_figure(figure: Mapping[str, Any]) -> go.Figure:
    """A fresh figure of a caller's validated raw heatmap and its plain-text labels.

    Raises HTTP 422 unless the first trace is a raw heatmap of finite numbers on a grid of at
    least 2 x 2.
    """
    import plotly.graph_objects as pgo

    data = figure.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise inline_error("data must be a non-empty list of traces.")
    trace: Mapping[str, Any] = data[0]
    if trace.get("type") != "heatmap":
        raise inline_error("the first trace must have type 'heatmap'.")
    heatmap = _inline_heatmap(trace)

    raw_layout = figure.get("layout")
    layout: Mapping[str, Any] = raw_layout if isinstance(raw_layout, dict) else {}
    meta = layout.get("meta")
    role = meta.get(FIGURE_ROLE_META_KEY, "") if isinstance(meta, dict) else ""
    if str(role).lower() == MARKED_FIGURE_ROLE:
        raise inline_error("it is labeled as a marked figure; send the raw spectroscopy figure.")

    return pgo.Figure(data=[pgo.Heatmap(**heatmap)], layout=pgo.Layout(**_inline_layout(layout)))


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

    Returns ``fig`` itself when no window is given. Raises HTTP 422 when fewer than
    two columns remain.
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
        raise HTTPException(status_code=422, detail=FREQUENCY_WINDOW_ERROR)
    return with_grid(fig, xs[keep], ys, zs[:, keep])


def drop_rows_from_top_power(fig: go.Figure, top_power: float) -> go.Figure:
    """Drop the power rows at or above ``top_power``, as a retry trim does.

    The qubit estimator measures peak heights from ``top_power`` and requires it to
    exceed every analyzed row. A ``top_power`` inside the sweep therefore drops the
    rows at or above it, leaving ``top_power`` as their ceiling. Returns ``fig``
    itself when no row is dropped. Raises HTTP 422 when fewer than two rows remain.
    """
    xs, ys, zs = heatmap_grid(fig)
    keep = ys < top_power
    if bool(keep.all()):
        return fig
    if int(keep.sum()) < MIN_ANALYSIS_POINTS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"top_power {top_power:g} dB leaves fewer than 2 power rows to analyze; "
                f"the sweep's rows span {float(ys.min()):g} to {float(ys.max()):g} dB."
            ),
        )
    return with_grid(fig, xs, ys[keep], zs[keep])
