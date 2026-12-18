"""Plotly JSON figures of the ``qm`` tasks' data and fits.

The figures are plain JSON in a ``FigureArtifact``, so QDash saves them without Plotly or an
image renderer. NaN and infinity become ``null``; they are never coerced to numbers.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np

from qdash.plugin_sdk import FigureArtifact

if TYPE_CHECKING:
    from qdash_qm.analysis.fitting import FitResult

_SWEEP_POINTS_FOR_FIT_CURVE = 400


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
    x_display = np.asarray(x, dtype=float) * x_scale
    traces: list[dict[str, Any]] = [
        {
            "type": "scatter",
            "mode": "markers",
            "name": "data",
            "x": _json_numbers(x_display),
            "y": _json_numbers(np.asarray(y, dtype=float)),
        }
    ]
    if fit is not None and fit.model is not None:
        dense = np.linspace(float(np.min(x)), float(np.max(x)), _SWEEP_POINTS_FOR_FIT_CURVE)
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": f"fit (R²={fit.r2:.3f})",
                "x": _json_numbers(dense * x_scale),
                "y": _json_numbers(fit.model(dense)),
            }
        )
    layout: dict[str, Any] = {
        "title": {"text": title},
        "xaxis": {"title": {"text": x_title}},
        "yaxis": {"title": {"text": y_title}},
    }
    if marker is not None and math.isfinite(marker):
        layout["shapes"] = [
            {
                "type": "line",
                "xref": "x",
                "yref": "paper",
                "x0": marker,
                "x1": marker,
                "y0": 0,
                "y1": 1,
                "line": {"dash": "dash"},
            }
        ]
        layout["annotations"] = [
            {
                "x": marker,
                "y": 1,
                "xref": "x",
                "yref": "paper",
                "text": marker_label,
                "showarrow": False,
                "yanchor": "bottom",
            }
        ]
    # The constructor, not the newer from_plotly_json helper, keeps SDK contract 1.0.0.
    return FigureArtifact(plotly_json={"data": traces, "layout": layout})


__all__ = ["fit_figure"]
