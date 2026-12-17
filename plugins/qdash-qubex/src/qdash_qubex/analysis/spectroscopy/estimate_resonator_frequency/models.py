"""Peak, resonance, and configuration types for resonator frequency estimation."""

from __future__ import annotations

import functools
import itertools
from dataclasses import dataclass, field
from operator import attrgetter
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_qubex.analysis.spectroscopy.bare_shift import BareShiftBoundary


# Readout resonators bare-shift across several bins; Purcell filters stay within two.
MIN_BARE_SHIFT_X_SPAN = 3


class Peak(NamedTuple):
    """Represents a detected peak with position and prominence."""

    x: int
    y: int
    prominence: float


class PeakGroup:
    """A group of related peaks in the high-power region."""

    def __init__(self, peaks: Sequence[Peak]) -> None:
        self.peaks = list(peaks)

    @functools.cached_property
    def bottom(self) -> Peak:
        """Get the peak with the lowest y (power) value."""
        return sorted(self.peaks, key=attrgetter("y"))[0]

    @property
    def x(self) -> int:
        """X position of the bottom peak."""
        return self.bottom.x

    @property
    def y(self) -> int:
        """Y position of the bottom peak."""
        return self.bottom.y


class Resonance:
    """Represents a detected resonance combining high and low power peaks."""

    def __init__(
        self,
        high_power_peaks: PeakGroup | None,
        low_power_peak: Peak | None,
        complementary_peaks: list[Peak] | None = None,
        representative_x: int | None = None,
    ) -> None:
        self.high_power_peaks = high_power_peaks
        self.low_power_peak = low_power_peak
        self.complementary_peaks = complementary_peaks or []
        self.representative_x = representative_x

    @property
    def x(self) -> int:
        """X position of the resonance."""
        if self.representative_x is not None:
            return self.representative_x
        if self.low_power_peak:
            return self.low_power_peak.x
        if self.high_power_peaks:
            return self.high_power_peaks.x
        return -1

    @functools.cached_property
    def score(self) -> tuple[bool, float, bool, float, float]:
        """Score tuple used to rank resonances.

        Order of preference (descending):
          1. has a high-power peak group
          2. high_power_x_span
          3. has a low-power peak
          4. high_power_grad (more strongly downward-sloped is better)
          5. max_prominence across all peaks
        """
        return (
            self.has_high_power_peaks,
            self.high_power_x_span,
            self.has_low_power_peak,
            self.high_power_grad,
            self.max_prominence,
        )

    @functools.cached_property
    def has_high_power_peaks(self) -> bool:
        return bool(self.high_power_peaks)

    @functools.cached_property
    def has_low_power_peak(self) -> bool:
        return bool(self.low_power_peak)

    @functools.cached_property
    def has_adjacent_low_power_peak(self) -> bool:
        if not self.high_power_peaks or not self.low_power_peak:
            return False
        return abs(self.high_power_peaks.bottom.y - self.low_power_peak.y) <= 1

    @functools.cached_property
    def high_power_grad(self) -> float:
        """Maximum (least-negative) downward gradient between high-power peaks."""
        if len(self.peaks) <= 1:
            return float("-inf")
        return max(self._compute_grad(p0, p1) for p0, p1 in itertools.combinations(self.peaks, 2))

    @functools.cached_property
    def high_power_x_span(self) -> float:
        """X span of high-power peaks; larger spans are preferred by script logic."""
        if not self.high_power_peaks:
            return float("-inf")
        xs = [peak.x for peak in self.high_power_peaks.peaks]
        return float(max(xs) - min(xs))

    @functools.cached_property
    def high_power_top_y(self) -> int | None:
        """Highest power row in which the high-power group is still detected."""
        if not self.high_power_peaks:
            return None
        return max(peak.y for peak in self.high_power_peaks.peaks)

    @functools.cached_property
    def high_power_prominence(self) -> float:
        if not self.high_power_peaks:
            return float("-inf")
        return max(peak.prominence for peak in self.high_power_peaks.peaks)

    @functools.cached_property
    def peaks(self) -> list[Peak]:
        """All peaks associated with this resonance."""
        peaks: list[Peak] = []
        if self.high_power_peaks:
            peaks.extend(self.high_power_peaks.peaks)
        peaks.extend(self.complementary_peaks)
        if self.low_power_peak:
            peaks.append(self.low_power_peak)
        return peaks

    @property
    def max_prominence(self) -> float:
        """Maximum prominence across all peaks of this resonance."""
        if not self.peaks:
            return 0.0
        return max(peak.prominence for peak in self.peaks)

    @staticmethod
    def _compute_grad(p0: Peak, p1: Peak) -> float:
        """Compute gradient between two peaks; -inf if not strictly downward."""
        if p0.x == p1.x:
            return float("-inf")
        grad = float((p1.y - p0.y) / (p1.x - p0.x))
        if grad > 0:
            return float("-inf")
        return grad


@dataclass
class FindPeaksConfig:
    """Configuration for peak detection."""

    smooth_sigma: float = 1.0
    distance: int = 10
    prominence: float = 0.35


@dataclass
class GroupPeaksConfig:
    """Configuration for high-power peak grouping."""

    x_backward_max: int = 2
    x_distance_max: int = 25


@dataclass
class ComposeResonancesConfig:
    """Configuration for high/low-power peak pairing into resonances."""

    x_distance_max: int = 25
    x_backward_max: int = 2


@dataclass
class GroupResonancesConfig:
    """Configuration for nearby-resonance grouping.

    ``purcell_filter_x_distance_max`` is the widest resonator-to-filter spacing
    (60 MHz at the default 2 MHz frequency step) within which a power-invariant
    resonance is treated as the Purcell filter of a power-dependent neighbor.
    """

    x_distance_max: int = 25
    purcell_filter_x_distance_max: int = 30


@dataclass
class EstimateResonatorFrequencyConfig:
    """Configuration for resonator frequency estimation."""

    num_resonators: int = 4
    high_power_min: float | None = -20.0
    high_power_max: float | None = 0.0
    low_power: float = -30.0
    find_peaks_conf_high: FindPeaksConfig = field(default_factory=FindPeaksConfig)
    find_peaks_conf_low: FindPeaksConfig = field(
        default_factory=lambda: FindPeaksConfig(distance=5, prominence=0.05)
    )
    group_peaks_conf: GroupPeaksConfig = field(default_factory=GroupPeaksConfig)
    compose_resonances_conf: ComposeResonancesConfig = field(
        default_factory=ComposeResonancesConfig
    )
    group_resonances_conf: GroupResonancesConfig = field(default_factory=GroupResonancesConfig)
    minimum_usable_power_correlation_coefficient_min: float = 0.9

    def with_boundary(self, boundary: BareShiftBoundary) -> EstimateResonatorFrequencyConfig:
        """Return a copy of this config with power bounds taken from a boundary."""
        return EstimateResonatorFrequencyConfig(
            num_resonators=self.num_resonators,
            high_power_min=boundary.high_power_min,
            high_power_max=boundary.high_power_max,
            low_power=boundary.low_power,
            find_peaks_conf_high=self.find_peaks_conf_high,
            find_peaks_conf_low=self.find_peaks_conf_low,
            group_peaks_conf=self.group_peaks_conf,
            compose_resonances_conf=self.compose_resonances_conf,
            group_resonances_conf=self.group_resonances_conf,
            minimum_usable_power_correlation_coefficient_min=(
                self.minimum_usable_power_correlation_coefficient_min
            ),
        )
