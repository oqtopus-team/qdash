"""Statistics and the fluctuation figure shared by repeated coherence measurements.

``CheckT1Average`` and ``CheckT2EchoAverage`` repeat one coherence measurement and
summarize the runs the same way; only the quantity name differs.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
import plotly.graph_objects as go
from plotly.subplots import make_subplots


def mean_and_std(values: npt.NDArray[np.floating[Any]]) -> tuple[float, float]:
    """The mean and sample standard deviation of ``values`` (0.0 for a single run)."""
    mean = float(np.mean(values))
    std = float(np.std(values, ddof=1)) if len(values) > 1 else 0.0
    return mean, std


def make_fluctuation_figure(
    values: npt.NDArray[np.floating[Any]],
    err_values: npt.NDArray[np.floating[Any]],
    r2_values: npt.NDArray[np.floating[Any]],
    qid: str,
    *,
    quantity: str,
    r2_threshold: float,
) -> go.Figure:
    """Create a 4-panel fluctuation analysis figure for ``quantity`` in microseconds."""
    fig = make_subplots(
        rows=2,
        cols=2,
        subplot_titles=(
            f"{quantity} Time Series",
            "Relative Fluctuation (%)",
            f"{quantity} Histogram",
            "R² per Run",
        ),
    )

    runs = np.arange(1, len(values) + 1)
    mean, std = mean_and_std(values)

    fig.add_trace(
        go.Scatter(
            x=runs,
            y=values,
            error_y={"type": "data", "array": err_values, "visible": True},
            mode="markers+lines",
            name=quantity,
            marker={"size": 6},
        ),
        row=1,
        col=1,
    )
    fig.add_hline(
        y=mean,
        line_dash="dash",
        line_color="red",
        annotation_text=f"Mean: {mean:.1f} μs",
        row=1,
        col=1,
    )

    rel_fluct = (values - mean) / mean * 100
    fig.add_trace(
        go.Scatter(
            x=runs,
            y=rel_fluct,
            mode="markers+lines",
            name="Fluctuation",
            marker={"size": 6, "color": "green"},
        ),
        row=1,
        col=2,
    )
    fig.add_hline(y=0, line_dash="dash", line_color="gray", row=1, col=2)

    fig.add_trace(
        go.Histogram(
            x=values,
            name=f"{quantity} Distribution",
            marker_color="steelblue",
        ),
        row=2,
        col=1,
    )

    fig.add_trace(
        go.Scatter(
            x=runs,
            y=r2_values,
            mode="markers+lines",
            name="R²",
            marker={"size": 6, "color": "purple"},
        ),
        row=2,
        col=2,
    )
    fig.add_hline(
        y=r2_threshold,
        line_dash="dash",
        line_color="red",
        annotation_text=f"Threshold: {r2_threshold}",
        row=2,
        col=2,
    )

    cv = (std / mean * 100) if mean > 0 else 0.0
    fig.update_layout(
        title_text=(
            f"{quantity} Fluctuation - {qid} (Mean: {mean:.1f}, Std: {std:.1f}, CV: {cv:.1f}%)"
        ),
        showlegend=False,
        width=600,
        height=500,
    )

    return fig
