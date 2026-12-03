"""Review figure for the resonator-to-qubit mapping grid."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from numpy.typing import ArrayLike

    from qdash.analysis.spectroscopy.resonator_qubit_mapping import (
        ResonatorCandidate,
        ResonatorQubitMappingResult,
    )

# Qubex figure style (qxvisualizer.style), restated here so this module does not
# import qubex. The selected cell also carries a text badge, so color never
# carries the outcome alone.
_FONT_FAMILY = "Times New Roman, Times, serif"
_TITLE_FONT_SIZE = 18
_SUBTITLE_FONT_SIZE = 13
_AXIS_TICKFONT_SIZE = 11
_AXIS_TITLEFONT_SIZE = 12
_SUBPLOT_TITLE_FONT_SIZE = 11
_SELECTED_COLOR = "#0C5DA5"  # Qubex blue
_AMBIGUOUS_COLOR = "#FF9500"  # Qubex orange
_IDLE_COLOR = "#9e9e9e"  # Qubex gray
_FILL_COLORS = {
    _SELECTED_COLOR: "rgba(12, 93, 165, 0.22)",
    _AMBIGUOUS_COLOR: "rgba(255, 149, 0, 0.22)",
    _IDLE_COLOR: "rgba(158, 158, 158, 0.20)",
}
_WINDOW_SHADE_COLOR = "rgba(12, 93, 165, 0.12)"  # light Qubex blue
_BADGE_TEXT_COLORS = {_SELECTED_COLOR: "white", _AMBIGUOUS_COLOR: "black"}
_PHASE_YAXIS_RANGE = (-0.1, math.pi + 0.15)


def create_mapping_grid_figure(
    frequencies: ArrayLike,
    traces_grid: Sequence[Sequence[ArrayLike | None]],
    result: ResonatorQubitMappingResult,
    qubit_labels: Sequence[str],
    candidates: Sequence[ResonatorCandidate] | None = None,
    withheld: Mapping[str, str] | None = None,
    windows: Mapping[str, tuple[float, float]] | None = None,
) -> go.Figure:
    """Draw every (qubit, candidate) phase trace in one grid for review.

    Rows are qubits and columns are candidates. Each subplot title carries the
    candidate frequency and score. The selected cell of each qubit is drawn in
    the status color with a ``SELECTED`` badge when mapped, or an ``AMBIGUOUS``
    badge when it is the unverified best guess; other cells stay gray. A mapped
    qubit listed in ``withheld`` gets a ``WITHHELD`` badge instead of
    ``SELECTED``. A published qubit listed in ``windows`` also gets its
    frequency window shaded on the selected cell. The row axis title states
    each qubit's status.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_grid: Phase traces indexed ``[qubit_row][candidate_column]``;
            ``None`` marks a pair that was not measured.
        result: Solved mapping whose rows and columns match the grid.
        qubit_labels: Display label of each qubit row.
        candidates: Candidates in column order; defaults to ``result.candidates``.
            They must match the result's candidates one for one.
        withheld: Mapped qids whose result is not published, with the reason, as
            returned by :func:`withheld_mapped_qids`.
        windows: Published qubit frequency window ``(window_min, window_max)`` in
            GHz keyed by qid. Ignored for qubits that are not published.

    Returns:
        The grid figure.

    Raises:
        ValueError: If the candidates, labels or grid do not match the result.
    """
    # Imported here because resonator_qubit_mapping re-exports this function.
    from qdash.analysis.spectroscopy.resonator_qubit_mapping import (
        _abs_phase_deviation,
        _format_ratio,
    )

    candidate_tuple = tuple(candidates) if candidates is not None else result.candidates
    if withheld is None:
        withheld = dict[str, str]()
    if windows is None:
        windows = dict[str, tuple[float, float]]()
    n_rows = len(result.qids)
    n_cols = len(candidate_tuple)
    if n_cols != len(result.candidates):
        raise ValueError(
            f"Expected {len(result.candidates)} candidates to match the result, got {n_cols}"
        )
    if result.score_matrix.shape != (n_rows, n_cols):
        raise ValueError(
            f"result.score_matrix must have shape ({n_rows}, {n_cols}), "
            f"got {result.score_matrix.shape}"
        )
    if len(qubit_labels) != n_rows:
        raise ValueError(f"Expected {n_rows} qubit labels, got {len(qubit_labels)}")
    if len(traces_grid) != n_rows or any(len(row) != n_cols for row in traces_grid):
        raise ValueError(f"traces_grid must be {n_rows} x {n_cols}")
    if n_rows == 0 or n_cols == 0:
        raise ValueError("The mapping grid needs at least one qubit and one candidate")
    x = np.asarray(frequencies, dtype=float).ravel()

    titles = [
        f"C{candidate.candidate_index} {candidate.frequency:.4f} GHz | "
        f"score {float(result.score_matrix[row, column]):.1f}"
        for row in range(n_rows)
        for column, candidate in enumerate(candidate_tuple)
    ]
    figure = make_subplots(
        rows=n_rows,
        cols=n_cols,
        shared_xaxes=True,
        subplot_titles=titles,
        horizontal_spacing=0.05,
        vertical_spacing=0.08,
    )
    figure.update_annotations(font_size=_SUBPLOT_TITLE_FONT_SIZE)

    for row, qid in enumerate(result.qids):
        outcome = result.outcomes[qid]
        published = outcome.status == "mapped" and qid not in withheld
        status_label = (
            "withheld" if outcome.status == "mapped" and not published else outcome.status
        )
        badge = (
            "SELECTED" if published else ("WITHHELD" if status_label == "withheld" else "AMBIGUOUS")
        )
        for column in range(n_cols):
            trace = traces_grid[row][column]
            selected = outcome.candidate_position == column
            color = _IDLE_COLOR
            if selected:
                color = _SELECTED_COLOR if published else _AMBIGUOUS_COLOR
            if trace is not None:
                y = _abs_phase_deviation(np.asarray(trace, dtype=float).ravel())
                figure.add_trace(
                    go.Scatter(
                        x=x[: y.size],
                        y=y,
                        mode="lines",
                        fill="tozeroy",
                        fillcolor=_FILL_COLORS[color],
                        line={"color": color, "width": 2.2 if selected else 1.3},
                        name=f"{qubit_labels[row]} / C{candidate_tuple[column].candidate_index}",
                        showlegend=False,
                        hovertemplate=(
                            f"{qubit_labels[row]} @ C{candidate_tuple[column].candidate_index}"
                            "<br>%{x:.4f} GHz<br>|Δφ| = %{y:.3f} rad<extra></extra>"
                        ),
                    ),
                    row=row + 1,
                    col=column + 1,
                )
            window = windows.get(qid) if selected and published else None
            if window is not None:
                figure.add_vrect(
                    x0=window[0],
                    x1=window[1],
                    fillcolor=_WINDOW_SHADE_COLOR,
                    line_width=0,
                    layer="below",
                    row=row + 1,
                    col=column + 1,
                )
            if selected:
                axis_suffix = _axis_suffix(row, column, n_cols)
                figure.add_shape(
                    type="rect",
                    xref=f"x{axis_suffix} domain",
                    yref=f"y{axis_suffix} domain",
                    x0=0,
                    x1=1,
                    y0=0,
                    y1=1,
                    line={"color": color, "width": 3},
                    layer="above",
                )
                figure.add_annotation(
                    xref=f"x{axis_suffix} domain",
                    yref=f"y{axis_suffix} domain",
                    x=0.98,
                    y=0.95,
                    xanchor="right",
                    yanchor="top",
                    text=badge,
                    showarrow=False,
                    font={"size": 10, "color": _BADGE_TEXT_COLORS[color]},
                    bgcolor=color,
                    borderpad=2,
                )
        figure.update_yaxes(
            title_text=f"{qubit_labels[row]}<br>{status_label}",
            row=row + 1,
            col=1,
        )

    for column in range(n_cols):
        figure.update_xaxes(title_text="Drive frequency (GHz)", row=n_rows, col=column + 1)
    figure.update_layout(
        title={
            "text": "Resonator-qubit mapping (1D high-power qubit spectroscopy)",
            "subtitle": {
                "text": (
                    f"best={result.best_total_score:.1f} "
                    f"runner-up={result.runner_up_total_score:.1f} "
                    f"margin={_format_ratio(result.margin_ratio)} | "
                    f"min_response_score={result.min_response_score:g} "
                    f"min_margin_ratio={result.min_margin_ratio:g}"
                ),
                "font": {"size": _SUBTITLE_FONT_SIZE, "family": "monospace"},
            },
            "font": {"size": _TITLE_FONT_SIZE},
        },
        font={"family": _FONT_FAMILY},
        paper_bgcolor="white",
        plot_bgcolor="rgba(0,0,0,0)",
        width=max(260 * n_cols, 600),
        height=max(180 * n_rows, 300) + 100,
        margin={"l": 70, "r": 30, "b": 60, "t": 100},
    )
    axis_style: dict[str, Any] = {
        "showline": True,
        "mirror": True,
        "linecolor": "black",
        "linewidth": 1,
        "ticks": "inside",
        "showgrid": False,
        "zeroline": False,
        "tickfont": {"size": _AXIS_TICKFONT_SIZE},
        "title_font": {"size": _AXIS_TITLEFONT_SIZE},
    }
    figure.update_xaxes(**axis_style)
    figure.update_yaxes(
        **axis_style,
        range=list(_PHASE_YAXIS_RANGE),
        tickvals=[0, 1, 2, 3],
    )
    return figure


def _axis_suffix(row: int, column: int, n_cols: int) -> str:
    index = row * n_cols + column + 1
    return "" if index == 1 else str(index)
