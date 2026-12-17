"""Estimate resonances from a figure and mark them on a copy.

The marking helpers live in :mod:`qdash_qubex.analysis.spectroscopy.resonator_frequency_figure`
and are re-exported here for callers of this package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import plotly.graph_objs as go

    from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.models import (
        EstimateResonatorFrequencyConfig,
        Resonance,
    )


from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.estimator import (
    estimate_resonator_frequency_from_figure,
)
from qdash_qubex.analysis.spectroscopy.resonator_frequency_figure import (
    MARKER_COLORS,
    annotate_resonator_assignments,
    create_marked_figure,
)

__all__ = [
    "MARKER_COLORS",
    "annotate_resonator_assignments",
    "create_marked_figure",
    "estimate_and_mark_figure",
]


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
