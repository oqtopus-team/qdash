"""Figure marking and resonator assignment annotations."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    import plotly.graph_objs as go

    from qdash.analysis.spectroscopy.bare_shift import BareShiftBoundary
    from qdash.analysis.spectroscopy.estimate_resonator_frequency.models import (
        EstimateResonatorFrequencyConfig,
        Resonance,
    )


from qdash.analysis.spectroscopy.estimate_resonator_frequency.estimator import (
    estimate_resonator_frequency_from_figure,
)
from qdash.analysis.spectroscopy.mux import qid_for_sorted_slot

# Default color palette for marking peaks
MARKER_COLORS = [
    "#636EFA",  # blue
    "#EF553B",  # red
    "#00CC96",  # green
    "#AB63FA",  # purple
    "#FFA15A",  # orange
    "#19D3F3",  # cyan
    "#FF6692",  # pink
    "#B6E880",  # lime
    "#FF97FF",  # magenta
    "#FECB52",  # yellow
]


def create_marked_figure(
    fig: go.Figure,
    resonances: list[Resonance],
    rejected_resonances: list[Resonance] | None = None,
    local_boundaries: list[BareShiftBoundary] | None = None,
    optimal_powers: list[float] | None = None,
    minimum_usable_power: float | None = None,
    show_high_power_peaks: bool = True,
    selected_color: str = "red",
    rejected_color: str = "orange",
) -> go.Figure:
    """Create a copy of the figure with resonance markers added.

    Args:
        fig: Original plotly figure containing the spectroscopy data.
        resonances: List of detected resonances to mark as selected.
        rejected_resonances: List of rejected resonances to mark differently.
        local_boundaries: Optional local bare-shift boundaries for resonances
            followed by rejected_resonances.
        optimal_powers: Optional optimal powers for resonances followed by
            rejected_resonances.
        minimum_usable_power: Optional minimum usable power to draw as a
            horizontal guide.
        show_high_power_peaks: Whether to show high-power peak markers.
        selected_color: Color for selected resonance vertical lines.
        rejected_color: Color for rejected resonance vertical lines.

    Returns:
        A new figure with markers added.
    """
    import plotly.graph_objects as pgo

    marked_fig = pgo.Figure(fig)

    trace = fig.data[0]
    xs = list(trace.x)
    ys = list(trace.y)

    all_resonances = list(resonances)
    if rejected_resonances is not None:
        all_resonances.extend(rejected_resonances)

    x_diff = float(xs[1] - xs[0]) if len(xs) > 1 else 0.0

    if show_high_power_peaks:
        peak_groups = sorted(
            [res.high_power_peaks for res in all_resonances if res.high_power_peaks is not None],
            key=lambda pg: pg.x,
        )

        for i, peak_group in enumerate(peak_groups):
            marker_xs = []
            marker_ys = []

            for peak in peak_group.peaks:
                marker_xs.append(xs[peak.x])
                marker_ys.append(ys[peak.y])

            color = MARKER_COLORS[i % len(MARKER_COLORS)]
            marked_fig.add_trace(
                pgo.Scatter(
                    x=marker_xs,
                    y=marker_ys,
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "x"},
                    showlegend=False,
                )
            )

    for i, resonance in enumerate(all_resonances):
        color = MARKER_COLORS[i % len(MARKER_COLORS)]
        if resonance.low_power_peak:
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.low_power_peak.x]],
                    y=[ys[resonance.low_power_peak.y]],
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "circle"},
                    showlegend=False,
                )
            )

        if resonance.complementary_peaks:
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[peak.x] for peak in resonance.complementary_peaks],
                    y=[ys[peak.y] for peak in resonance.complementary_peaks],
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "diamond"},
                    showlegend=False,
                )
            )

        if local_boundaries is not None and i < len(local_boundaries):
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.x] + x_diff * 8],
                    y=[local_boundaries[i].low_power],
                    mode="markers",
                    marker={"color": color, "size": 6, "symbol": "triangle-left"},
                    showlegend=False,
                )
            )

        if optimal_powers is not None and i < len(optimal_powers):
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.x]],
                    y=[optimal_powers[i]],
                    mode="markers",
                    marker={
                        "color": color,
                        "size": 10,
                        "symbol": "star",
                        "line": {"color": "white", "width": 1},
                    },
                    showlegend=False,
                )
            )

    for resonance in resonances:
        marked_fig.add_vline(
            x=xs[resonance.x],
            line_width=1,
            line_color=selected_color,
            line_dash="dash",
        )

    if rejected_resonances is not None:
        for resonance in rejected_resonances:
            marked_fig.add_vline(
                x=xs[resonance.x],
                line_width=1,
                line_color=rejected_color,
                line_dash="dash",
            )

    if minimum_usable_power is not None:
        marked_fig.add_hline(
            y=minimum_usable_power,
            line_width=1,
            line_color="yellow",
            line_dash="dot",
        )

    return marked_fig


def annotate_resonator_assignments(
    fig: go.Figure,
    *,
    mux_index: int,
    sorted_slots: Sequence[int | None],
    frequencies: Sequence[float],
    peak_positions: dict[int, int],
    assignment_mode: str,
) -> go.Figure:
    """Label each assigned resonance with its qubit and sorted slot.

    Each resonance with a sorted slot gets a ``Qnn / sK`` label above the plot,
    and a partial assignment mode is noted in the top-left corner.

    Args:
        fig: Marked figure to annotate in place.
        mux_index: Index of the MUX (``qid // NUM_RESONATORS``).
        sorted_slots: Sorted resonator slot per detected frequency, as returned by
            ``guess_sorted_slots_for_partial_mux``.
        frequencies: Detected resonance frequencies (GHz).
        peak_positions: Mapping from qubit offset in the MUX to its sorted slot.
        assignment_mode: Assignment mode from ``guess_sorted_slots_for_partial_mux``.

    Returns:
        The annotated ``fig``.
    """
    assigned_slots = set(peak_positions.values())
    for sorted_slot, frequency in zip(sorted_slots, frequencies, strict=False):
        # Extra resonances beyond the MUX's slots have no qubit to label.
        if sorted_slot is None or sorted_slot not in assigned_slots:
            continue
        qubit = qid_for_sorted_slot(mux_index, sorted_slot, peak_positions)
        fig.add_annotation(
            x=frequency,
            y=1.02,
            yref="paper",
            text=f"Q{qubit:02d} / s{sorted_slot}",
            showarrow=False,
            font={"color": "red", "size": 11},
            align="center",
        )
    if assignment_mode != "full":
        fig.add_annotation(
            xref="paper",
            yref="paper",
            x=0.01,
            y=1.08,
            text=assignment_mode,
            showarrow=False,
            font={"color": "red", "size": 11},
            align="left",
        )
    return fig


def estimate_and_mark_figure(
    fig: go.Figure,
    config: EstimateResonatorFrequencyConfig | None = None,
    show_rejected: bool = True,
) -> tuple[go.Figure, list[Resonance], list[float]]:
    """Estimate resonator frequencies and create a marked figure.

    Args:
        fig: Plotly figure containing the spectroscopy data.
        config: Configuration for the estimation algorithm.
        show_rejected: Whether to show rejected resonances on the marked figure.

    Returns:
        A tuple of (marked_figure, resonances, frequencies).
    """
    resonances, rejected, frequencies = estimate_resonator_frequency_from_figure(fig, config)

    marked_fig = create_marked_figure(
        fig,
        resonances,
        rejected_resonances=rejected if show_rejected else None,
    )

    return marked_fig, resonances, frequencies
