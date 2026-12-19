"""Plotly JSON figures of the ``qm`` tasks' data and fits.

The figures are plain JSON in a ``FigureArtifact``, so QDash saves them without Plotly or an
image renderer. NaN and infinity become ``null``; they are never coerced to numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash.plugin_sdk import FigureArtifact

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_qm.analysis.fitting import FitResult, IQClassification

_SWEEP_POINTS_FOR_FIT_CURVE = 400
_HISTOGRAM_BINS = 60


@dataclass(frozen=True, eq=False)
class Series:
    """One data series of a figure and, when there is one, its fit."""

    name: str
    x: np.ndarray
    y: np.ndarray
    fit: FitResult | None = None


def _json_numbers(values: np.ndarray) -> list[float | None]:
    """Return ``values`` as JSON numbers, with NaN and infinity as ``null``."""
    return [float(v) if math.isfinite(v) else None for v in np.ravel(values).astype(float)]


def fit_figure(
    *,
    title: str,
    x: np.ndarray,
    y: np.ndarray,
    x_title: str,
    y_title: str,
    fit: FitResult | None = None,
    x_scale: float = 1.0,
    marker: float | None = None,
    marker_label: str = "",
) -> FigureArtifact:
    """Return a Plotly JSON figure of the data and, when there is one, the fitted curve.

    ``x`` is in the experiment's units; ``x_scale`` converts it for display, and ``marker``
    is a vertical line at a display-unit value. No Plotly or image renderer is needed.
    """
    return series_figure(
        title=title,
        series=[Series(name="data", x=x, y=y, fit=fit)],
        x_title=x_title,
        y_title=y_title,
        x_scale=x_scale,
        marker=marker,
        marker_label=marker_label,
    )


def series_figure(
    *,
    title: str,
    series: Sequence[Series],
    x_title: str,
    y_title: str,
    x_scale: float = 1.0,
    marker: float | None = None,
    marker_label: str = "",
) -> FigureArtifact:
    """Return a Plotly JSON figure of several data series, each with its fitted curve."""
    traces: list[dict[str, Any]] = []
    for item in series:
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": item.name,
                "x": _json_numbers(np.asarray(item.x, dtype=float) * x_scale),
                "y": _json_numbers(np.asarray(item.y, dtype=float)),
            }
        )
        fit = item.fit
        if fit is not None and fit.model is not None:
            dense = np.linspace(
                float(np.min(item.x)), float(np.max(item.x)), _SWEEP_POINTS_FOR_FIT_CURVE
            )
            label = "fit" if len(series) == 1 else f"{item.name} fit"
            traces.append(
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": f"{label} (R²={fit.r2:.3f})",
                    "x": _json_numbers(dense * x_scale),
                    "y": _json_numbers(fit.model(dense)),
                }
            )
    layout = _layout(title, x_title, y_title)
    if marker is not None and math.isfinite(marker):
        _add_marker(layout, marker, marker_label)
    # The constructor, not the newer from_plotly_json helper, keeps SDK contract 1.0.0.
    return FigureArtifact(plotly_json={"data": traces, "layout": layout})


def iq_blobs_figures(
    *,
    title: str,
    iq_0: np.ndarray,
    iq_1: np.ndarray,
    classification: IQClassification | None,
) -> list[FigureArtifact]:
    """Return the single-shot IQ scatter and, with a discriminator, the projected histograms.

    The scatter draws the threshold as a line across the axis between the state means.
    """
    shots_0 = np.asarray(iq_0, dtype=np.complex128).ravel()
    shots_1 = np.asarray(iq_1, dtype=np.complex128).ravel()
    traces: list[dict[str, Any]] = [
        _iq_trace("|0⟩", shots_0),
        _iq_trace("|1⟩", shots_1),
    ]
    layout = _layout(f"{title}: IQ plane", "I (a.u.)", "Q (a.u.)")
    layout["yaxis"]["scaleanchor"] = "x"
    if classification is None:
        return [FigureArtifact(plotly_json={"data": traces, "layout": layout})]
    means = np.array([classification.mean_0, classification.mean_1])
    traces.append(
        {
            "type": "scatter",
            "mode": "markers",
            "name": "means",
            "x": _json_numbers(means.real),
            "y": _json_numbers(means.imag),
            "marker": {"symbol": "x", "size": 12},
        }
    )
    finite = np.concatenate([shots_0, shots_1])
    finite = finite[np.isfinite(finite)]
    half_length = float(np.max(np.abs(finite - finite.mean()))) if finite.size else 1.0
    center = classification.threshold * classification.axis
    across = 1j * classification.axis * half_length
    ends = np.array([center - across, center + across])
    traces.append(
        {
            "type": "scatter",
            "mode": "lines",
            "name": "threshold",
            "x": _json_numbers(ends.real),
            "y": _json_numbers(ends.imag),
            "line": {"dash": "dash"},
        }
    )
    scatter = FigureArtifact(plotly_json={"data": traces, "layout": layout})
    projected = np.concatenate([classification.projected_0, classification.projected_1])
    bins = np.histogram_bin_edges(projected, bins=_HISTOGRAM_BINS)
    histogram_traces = [
        _histogram_trace("|0⟩", classification.projected_0, bins),
        _histogram_trace("|1⟩", classification.projected_1, bins),
    ]
    confusion = classification.confusion
    histogram_layout = _layout(
        f"{title}: F={classification.average_fidelity:.3f}, p(0|0)={confusion[0, 0]:.3f}, "
        f"p(1|1)={confusion[1, 1]:.3f}",
        "Projected signal (a.u.)",
        "Shots",
    )
    histogram_layout["barmode"] = "overlay"
    _add_marker(histogram_layout, classification.threshold, "threshold")
    histogram = FigureArtifact(plotly_json={"data": histogram_traces, "layout": histogram_layout})
    return [scatter, histogram]


def _iq_trace(name: str, shots: np.ndarray) -> dict[str, Any]:
    return {
        "type": "scattergl",
        "mode": "markers",
        "name": name,
        "x": _json_numbers(shots.real),
        "y": _json_numbers(shots.imag),
        "marker": {"size": 3, "opacity": 0.4},
    }


def _histogram_trace(name: str, values: np.ndarray, edges: np.ndarray) -> dict[str, Any]:
    counts, _ = np.histogram(values, bins=edges)
    return {
        "type": "bar",
        "name": name,
        "x": _json_numbers((edges[1:] + edges[:-1]) / 2),
        "y": [int(c) for c in counts],
        "opacity": 0.6,
    }


def _layout(title: str, x_title: str, y_title: str) -> dict[str, Any]:
    return {
        "title": {"text": title},
        "xaxis": {"title": {"text": x_title}},
        "yaxis": {"title": {"text": y_title}},
    }


def _add_marker(layout: dict[str, Any], x: float, label: str) -> None:
    """Draw a dashed vertical line at ``x`` with ``label`` above the plot."""
    layout["shapes"] = [
        {
            "type": "line",
            "xref": "x",
            "yref": "paper",
            "x0": x,
            "x1": x,
            "y0": 0,
            "y1": 1,
            "line": {"dash": "dash"},
        }
    ]
    layout["annotations"] = [
        {
            "x": x,
            "y": 1,
            "xref": "x",
            "yref": "paper",
            "text": label,
            "showarrow": False,
            "yanchor": "bottom",
        }
    ]


__all__ = ["Series", "fit_figure", "iq_blobs_figures", "series_figure"]
