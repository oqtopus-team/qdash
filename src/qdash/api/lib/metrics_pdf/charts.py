"""Plotly chart builders for qubit heatmaps, coupling graphs and CDF charts in the metrics PDF."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import plotly.graph_objects as go

from qdash.api.lib.metrics_pdf.types import EdgeAnnotation, MetricData
from qdash.common.visualization.chip_geometry import (
    ChipGeometry,
    create_data_matrix,
    get_qubit_position,
)

if TYPE_CHECKING:
    from qdash.api.lib.metrics_pdf.types import CdfSeries
    from qdash.common.config.metrics import CdfGroup
    from qdash.common.config.topology import TopologyDefinition

NODE_SIZE = 48

NODE_SIZE_DEFAULT = 48
TEXT_SIZE_DEFAULT = 18
NODE_SIZE_COMPACT = 28
TEXT_SIZE_COMPACT = 10

# Simplified viridis stops: dark purple, blue, teal, green, yellow
_VIRIDIS_STOPS: tuple[tuple[int, int, int], ...] = (
    (68, 1, 84),
    (59, 82, 139),
    (33, 145, 140),
    (94, 201, 98),
    (253, 231, 37),
)

# Blue, green, amber, red, purple, cyan
_CDF_LINE_COLORS = ("#3b82f6", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#06b6d4")


def create_coupling_graph(
    metric_data: MetricData,
    metric_scale: float,
    geometry: ChipGeometry,
    topology: TopologyDefinition | None,
) -> go.Figure:
    """Create a chip graph whose coupling edges are colored and labelled by value."""
    size = 4 * NODE_SIZE * geometry.grid_size
    layout = go.Layout(
        title=None,  # The PDF page header carries the title
        width=size,
        height=size,
        margin={"b": 20, "l": 20, "r": 20, "t": 20},
        xaxis={
            "ticks": "",
            "showgrid": False,
            "zeroline": False,
            "showticklabels": False,
            "constrain": "domain",
        },
        yaxis={
            "ticks": "",
            "autorange": "reversed",
            "showgrid": False,
            "zeroline": False,
            "showticklabels": False,
        },
        plot_bgcolor="white",
        showlegend=False,
        hovermode="closest",
    )

    edge_traces, edge_annotations = create_coupling_edge_traces(metric_data, metric_scale, geometry)
    data = [
        create_mux_node_trace(geometry, topology),
        *edge_traces,
        *create_qubit_node_traces(geometry),
    ]
    fig = go.Figure(data=data, layout=layout)
    # Annotations, unlike scatter text, support a background and rotation
    for annotation in edge_annotations:
        fig.add_annotation(**annotation)
    return fig


def _mux_boxes(
    geometry: ChipGeometry, topology: TopologyDefinition | None
) -> list[tuple[float, float, float, float]]:
    """Return ``(x0, y0, x1, y1)`` outlines of each MUX."""
    if topology is None:
        # Chips without a topology keep the legacy 2x2 MUX blocks
        mux_size = geometry.mux_size
        muxes_per_row = geometry.grid_size // mux_size
        return [
            (
                mux_col * mux_size - 0.5,
                mux_row * mux_size - 0.5,
                (mux_col + 1) * mux_size - 0.5,
                (mux_row + 1) * mux_size - 0.5,
            )
            for mux_row in range(muxes_per_row)
            for mux_col in range(muxes_per_row)
        ]

    if not topology.visualization.show_mux_boundaries:
        return []
    # Outline each declared MUX around its member positions. Standalone qubits get no
    # box, and layouts with missing corners no phantom box.
    boxes: list[tuple[float, float, float, float]] = []
    for members in topology.muxes.values():
        positions = [topology.qubits[qid] for qid in members]
        boxes.append(
            (
                min(pos.col for pos in positions) - 0.5,
                min(pos.row for pos in positions) - 0.5,
                max(pos.col for pos in positions) + 0.5,
                max(pos.row for pos in positions) + 0.5,
            )
        )
    return boxes


def create_mux_node_trace(
    geometry: ChipGeometry, topology: TopologyDefinition | None
) -> go.Scatter:
    """Create a line trace outlining the MUX boundaries."""
    shapes_x: list[float | None] = []
    shapes_y: list[float | None] = []
    for x0, y0, x1, y1 in _mux_boxes(geometry, topology):
        shapes_x.extend([x0, x1, x1, x0, x0, None])
        shapes_y.extend([y0, y0, y1, y1, y0, None])

    return go.Scatter(
        x=shapes_x,
        y=shapes_y,
        mode="lines",
        line={"color": "lightgray", "width": 2},
        hoverinfo="skip",
    )


def create_qubit_node_traces(geometry: ChipGeometry) -> list[go.Scatter]:
    """Create the labelled qubit node trace."""
    qids = range(geometry.n_qubits)
    positions = [get_qubit_position(geometry, qid) for qid in qids]
    node_trace = go.Scatter(
        x=[col for _, col in positions],
        y=[row for row, _ in positions],
        mode="markers+text",
        marker={
            "size": NODE_SIZE * 1.2,
            "color": "lightblue",
            "line": {"color": "darkblue", "width": 2},
        },
        text=[str(qid) for qid in qids],
        textposition="middle center",
        textfont={"size": 12, "color": "black", "weight": "bold"},
        hoverinfo="text",
        hovertext=[f"Q{qid}" for qid in qids],
    )
    return [node_trace]


def _coupling_values(metric_data: MetricData, metric_scale: float) -> dict[tuple[int, int], float]:
    """Return scaled values keyed by ``(qid1, qid2)``, skipping malformed keys."""
    values: dict[tuple[int, int], float] = {}
    for key, metric_value in metric_data.items():
        if metric_value.value is None:
            continue
        try:
            parts = key.split("-")
            qid1, qid2 = int(parts[0]), int(parts[1])
        except (ValueError, IndexError):
            continue
        values[(qid1, qid2)] = metric_value.value * metric_scale
    return values


def create_coupling_edge_traces(
    metric_data: MetricData,
    metric_scale: float,
    geometry: ChipGeometry,
) -> tuple[list[go.Scatter], list[EdgeAnnotation]]:
    """Create colored edge traces and value label annotations for couplings."""
    traces: list[go.Scatter] = []
    annotations: list[EdgeAnnotation] = []
    coupling_values = _coupling_values(metric_data, metric_scale)
    if not coupling_values:
        return traces, annotations

    min_val = min(coupling_values.values())
    max_val = max(coupling_values.values())
    val_range = max_val - min_val if max_val != min_val else 1

    for (qid1, qid2), value in coupling_values.items():
        row1, col1 = get_qubit_position(geometry, qid1)
        row2, col2 = get_qubit_position(geometry, qid2)
        normalized = (value - min_val) / val_range

        traces.append(
            go.Scatter(
                x=[col1, col2],
                y=[row1, row2],
                mode="lines",
                line={"color": viridis_color(normalized), "width": 26},
                hoverinfo="skip",
            )
        )

        # Contrast the label against the edge brightness
        dark_edge = normalized < 0.5
        annotations.append(
            EdgeAnnotation(
                x=(col1 + col2) / 2,
                y=(row1 + row2) / 2,
                text=f"<b>{value:.1f}</b>",
                showarrow=False,
                font={
                    "size": 16,
                    "color": "white" if dark_edge else "rgb(10,10,10)",
                    "family": "Arial",
                },
                bgcolor="rgba(0,0,0,0.35)" if dark_edge else "rgba(255,255,255,0.5)",
                borderpad=2,
                textangle=90 if col1 == col2 else 0,
                xanchor="center",
                yanchor="middle",
            )
        )

    return traces, annotations


def viridis_color(normalized: float) -> str:
    """Interpolate an ``rgb(...)`` color on a viridis-like scale for a value in [0, 1]."""
    idx = normalized * (len(_VIRIDIS_STOPS) - 1)
    lower_idx = int(idx)
    upper_idx = min(lower_idx + 1, len(_VIRIDIS_STOPS) - 1)
    frac = idx - lower_idx
    lower = _VIRIDIS_STOPS[lower_idx]
    upper = _VIRIDIS_STOPS[upper_idx]
    r, g, b = (int(lo * (1 - frac) + hi * frac) for lo, hi in zip(lower, upper, strict=True))
    return f"rgb({r},{g},{b})"


def create_cdf_chart(cdf_group: CdfGroup, series: list[CdfSeries]) -> go.Figure | None:
    """Create a CDF chart with a median marker per series, or ``None`` without data."""
    if not series:
        return None

    fig = go.Figure()
    for metric in series:
        values = metric.values
        n = len(values)
        min_val = values[0]
        max_val = values[-1]
        val_range = max_val - min_val if max_val != min_val else 1
        extension = val_range * 0.05

        # Flat tails at 0% and 100% frame the step curve
        cdf_x = [min_val - extension, *values, max_val + extension]
        cdf_y = [0.0, *(((i + 1) / n) * 100 for i in range(n)), 100.0]
        color = _CDF_LINE_COLORS[metric.color_index % len(_CDF_LINE_COLORS)]
        median = values[n // 2]

        fig.add_trace(
            go.Scatter(
                x=cdf_x,
                y=cdf_y,
                mode="lines",
                name=f"{metric.title} (n={n})",
                line={"color": color, "width": 2, "shape": "hv"},
                hovertemplate=(
                    f"{metric.title}: %{{x:.3f}}<br>Percentile: %{{y:.1f}}%<extra></extra>"
                ),
            )
        )
        fig.add_trace(
            go.Scatter(
                x=[median, median],
                y=[0, 50],
                mode="lines",
                name=f"{metric.title} Median: {median:.2f}",
                line={"color": color, "width": 1, "dash": "dot"},
                hoverinfo="skip",
            )
        )

    fig.update_layout(
        title=None,
        xaxis={
            "title": {"text": f"{cdf_group.title} ({cdf_group.unit})", "font": {"size": 14}},
            "gridcolor": "rgba(128,128,128,0.2)",
            "zeroline": False,
        },
        yaxis={
            "title": {"text": "Cumulative %", "font": {"size": 14}},
            "range": [0, 100],
            "gridcolor": "rgba(128,128,128,0.2)",
            "zeroline": False,
        },
        showlegend=True,
        legend={
            "orientation": "h",
            "yanchor": "top",
            "y": -0.15,
            "xanchor": "center",
            "x": 0.5,
            "font": {"size": 11},
            "bgcolor": "rgba(255,255,255,0.8)",
        },
        margin={"l": 70, "r": 40, "t": 30, "b": 100},
        width=500,
        height=450,
        plot_bgcolor="white",
        paper_bgcolor="white",
    )
    return fig


def _format_qubit_text(qid: int, scaled_value: float, metric_title: str, metric_unit: str) -> str:
    """Format qubit label text for heatmap cells."""
    label = f"Q{qid:03d}"
    if "fidelity" in metric_title.lower() or "%" in metric_unit:
        return f"{label}<br>{scaled_value:.2f}%"
    if metric_unit in ["GHz", "MHz"]:
        return f"{label}<br>{scaled_value:.3f}<br>{metric_unit}"
    if metric_unit in ["\u00b5s", "ns"]:
        return f"{label}<br>{scaled_value:.2f}<br>{metric_unit}"
    return f"{label}<br>{scaled_value:.3f}<br>{metric_unit}"


def create_qubit_heatmap(
    metric_data: dict[str, Any],
    geometry: ChipGeometry,
    metric_scale: float,
    metric_title: str,
    metric_unit: str,
    *,
    node_size: int = NODE_SIZE_DEFAULT,
    text_size: int = TEXT_SIZE_DEFAULT,
    compact: bool = False,
) -> go.Figure:
    """Create a Plotly heatmap for qubit metrics."""
    if compact:
        node_size = NODE_SIZE_COMPACT
        text_size = TEXT_SIZE_COMPACT

    values: list[float] = []
    texts: list[str] = []

    for qid in range(geometry.n_qubits):
        qid_str = str(qid)
        metric_value = metric_data.get(qid_str)

        if metric_value and metric_value.value is not None:
            scaled_value = metric_value.value * metric_scale
            values.append(scaled_value)
            texts.append(_format_qubit_text(qid, scaled_value, metric_title, metric_unit))
        else:
            values.append(math.nan)
            texts.append("N/A")

    value_matrix = create_data_matrix(geometry, values)
    text_matrix = create_data_matrix(geometry, texts, default="N/A")

    fig = go.Figure(
        go.Heatmap(
            z=value_matrix,
            text=text_matrix,
            colorscale="Viridis",
            hoverinfo="text",
            hovertext=text_matrix,
            texttemplate="%{text}",
            showscale=compact,
            textfont={"family": "monospace", "size": text_size, "weight": "bold"},
        )
    )

    width = 3 * node_size * geometry.grid_size
    height = 3 * node_size * geometry.grid_size
    layout_kwargs: dict[str, Any] = {
        "showlegend": False,
        "xaxis": {
            "ticks": "",
            "linewidth": 1,
            "showgrid": False,
            "zeroline": False,
            "showticklabels": False,
        },
        "yaxis": {
            "ticks": "",
            "autorange": "reversed",
            "linewidth": 1,
            "showgrid": False,
            "zeroline": False,
            "showticklabels": False,
        },
        "width": width,
        "height": height,
    }

    if compact:
        layout_kwargs["title"] = {"text": metric_title, "font": {"size": 14}}
        layout_kwargs["margin"] = {"b": 30, "l": 20, "r": 60, "t": 40}
    else:
        layout_kwargs["title"] = None
        layout_kwargs["margin"] = {"b": 20, "l": 20, "r": 20, "t": 20}

    fig.update_layout(**layout_kwargs)
    return fig
