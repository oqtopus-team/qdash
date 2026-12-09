"""Shared plotting for the gate coherence-limit tasks."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import plotly.graph_objects as go

if TYPE_CHECKING:
    from collections.abc import Callable


def make_gate_time_sweep_figure(
    *,
    gate_time: float,
    fidelity: float,
    coherence_limit: Callable[[float], float],
    title: str,
) -> go.Figure:
    """Plot the coherence-limited fidelity against gate time around the current gate."""
    sweep_half_range = gate_time * 2
    gt_min = max(1, gate_time - sweep_half_range)
    gt_max = gate_time + sweep_half_range
    gate_times = np.linspace(gt_min, gt_max, 200)
    fidelities = [coherence_limit(gt) for gt in gate_times]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=gate_times,
            y=fidelities,
            mode="lines",
            name="Coherence Limit",
            line={"color": "steelblue", "width": 2},
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[gate_time],
            y=[fidelity],
            mode="markers",
            name=f"Current ({gate_time:.0f} ns)",
            marker={"color": "red", "size": 10, "symbol": "diamond"},
        )
    )
    # Crosshair lines at the current operating point
    fig.add_vline(
        x=gate_time,
        line_dash="dash",
        line_color="gray",
        line_width=1,
    )
    fig.add_hline(
        y=fidelity,
        line_dash="dash",
        line_color="gray",
        line_width=1,
        annotation_text=f"{fidelity:.6f}",
        annotation_position="top right",
    )

    fig.update_layout(
        title=title,
        xaxis_title="Gate Time (ns)",
        yaxis_title="Fidelity",
        showlegend=True,
        width=600,
        height=400,
    )
    return fig
