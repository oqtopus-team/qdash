"""Resonator frequency estimation from spectroscopy data.

This package provides functions to estimate resonator frequencies from
2D power-frequency spectroscopy data by detecting peaks in high-power
and low-power regions and scoring them to identify genuine resonances.

- :mod:`.models`: peak, resonance, and configuration types
- :mod:`.detection`: peak detection and resonance composition
- :mod:`.selection`: resonance scoring and selection
- :mod:`.power`: readout power estimation
- :mod:`.estimator`: public estimation entry points
- :mod:`.plotting`: figure marking and assignment annotations
"""

from qdash.analysis.spectroscopy.estimate_resonator_frequency.estimator import (
    estimate_resonator_frequency,
    estimate_resonator_frequency_from_figure,
)
from qdash.analysis.spectroscopy.estimate_resonator_frequency.models import (
    MIN_BARE_SHIFT_X_SPAN,
    ComposeResonancesConfig,
    EstimateResonatorFrequencyConfig,
    FindPeaksConfig,
    GroupPeaksConfig,
    GroupResonancesConfig,
    Peak,
    PeakGroup,
    Resonance,
)
from qdash.analysis.spectroscopy.estimate_resonator_frequency.plotting import (
    MARKER_COLORS,
    annotate_resonator_assignments,
    create_marked_figure,
    estimate_and_mark_figure,
)
from qdash.analysis.spectroscopy.estimate_resonator_frequency.power import (
    CorrelationBasedMinimumUsablePowerEstimator,
    estimate_local_bare_shift_boundary,
    estimate_minimum_usable_power,
    estimate_optimal_powers,
)
from qdash.analysis.spectroscopy.estimate_resonator_frequency.selection import (
    _diverse_resonance_score,
    _needs_diverse_reselection,
    _refine_high_power_only_resonance_x,
    _select_diverse_resonances,
    _select_local_resonance,
    _select_resonances,
)

__all__ = [
    "MARKER_COLORS",
    "MIN_BARE_SHIFT_X_SPAN",
    "ComposeResonancesConfig",
    "CorrelationBasedMinimumUsablePowerEstimator",
    "EstimateResonatorFrequencyConfig",
    "FindPeaksConfig",
    "GroupPeaksConfig",
    "GroupResonancesConfig",
    "Peak",
    "PeakGroup",
    "Resonance",
    "_diverse_resonance_score",
    "_needs_diverse_reselection",
    "_refine_high_power_only_resonance_x",
    "_select_diverse_resonances",
    "_select_local_resonance",
    "_select_resonances",
    "annotate_resonator_assignments",
    "create_marked_figure",
    "estimate_and_mark_figure",
    "estimate_local_bare_shift_boundary",
    "estimate_minimum_usable_power",
    "estimate_optimal_powers",
    "estimate_resonator_frequency",
    "estimate_resonator_frequency_from_figure",
]
