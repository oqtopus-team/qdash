"""Qubit frequency estimation from spectroscopy data.

This module provides functions to estimate qubit frequencies (f01, f12) from
2D power-frequency spectroscopy data by detecting peaks using image binarization
and labeling techniques.
"""

from __future__ import annotations

import functools
import itertools
import math
import operator
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, cast

import numpy as np
import numpy.typing as npt
import scipy.ndimage

from qdash.analysis.spectroscopy.representative_y import (
    FirstPointMeetingWidthFromTipStrategy,
    HorizontalRunLengthEstimator,
    PeakRepresentativeYStrategy,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    import plotly.graph_objs as go


@dataclass
class EstimateQubitFrequencyConfig:
    """Configuration for qubit frequency estimation."""

    binarize_threshold_sigma_plus: float = 3.0
    binarize_threshold_sigma_minus: float = -2.0
    top_power: float = 0.0
    f01_height_min: float = 14.9
    f01_moment_thresholds: tuple[float, ...] = (0.1, 1750.0, 3600.0, 5000.0, 15000.0)
    f12_distance_min: float = 0.125
    f12_distance_max: float = 0.5
    f12_height_min: float = 14.9

    def __post_init__(self) -> None:
        self._validate()

    def _validate(self) -> None:
        if self.binarize_threshold_sigma_plus <= 0:
            raise ValueError("binarize_thresholds_sigma_plus must be positive")

        if self.binarize_threshold_sigma_minus >= 0:
            raise ValueError("binarize_thresholds_sigma_minus must be negative")

        if self.f01_height_min <= 0:
            raise ValueError("f01_height_min must be > 0")

        if len(self.f01_moment_thresholds) == 0 or any(
            b <= a for a, b in itertools.pairwise(self.f01_moment_thresholds)
        ):
            raise ValueError("f01_moment_thresholds must be strictly increasing")

        if self.f12_distance_min < 0 or self.f12_distance_min > self.f12_distance_max:
            raise ValueError("bad f12 distance range")

        if self.f12_height_min <= 0:
            raise ValueError("f12_height_min must be > 0")


class F01Result(NamedTuple):
    """Result of f01 (qubit) frequency detection."""

    idx_x: int
    idx_y: int
    frequency: float
    repr_db: float
    label: int
    moment: float
    quality_level: int


class F12Result(NamedTuple):
    """Result of f12 frequency detection."""

    idx_x: int
    idx_y: int
    frequency: float


class Peak(NamedTuple):
    """Represents a detected peak region."""

    x_start: int
    x_end: int
    height: int
    height_db: float
    frequency_right: float


@dataclass
class QubitFrequencyResult:
    """Result of qubit frequency estimation."""

    f01: F01Result | None = None
    f12: F12Result | None = None

    @property
    def anharmonicity(self) -> float | None:
        """Calculate anharmonicity alpha = f12 - f01 = (f02 - f01) - f01.

        The anharmonicity is defined as:
            alpha = f02 - 2*f01
        Since f12 = f02 - f01, we have:
            alpha = (f01 + f12) - 2*f01 = f12 - f01

        Returns:
            Anharmonicity in GHz, or None if f01 or f12 is not detected.
            Typically negative for transmon qubits (around -200 to -300 MHz).
        """
        if self.f01 is None or self.f12 is None:
            return None
        return self.f12.frequency - self.f01.frequency


RETRY_TRIM_MAX_ROWS = 2

PHASE_LIKE_TOLERANCE = 1e-6
"""Slack above pi (rad) still treated as wrapped phase data."""

MIN_PHASE_ROBUST_SIGMA = 0.25
"""Floor (rad) for the robust phase scale so pure-noise images do not over-binarize."""

MARKED_FIGURE_COLORBAR_TITLE = "Abs. phase shift (rad)"


def is_wrapped_phase(zs: npt.NDArray[np.float64]) -> bool:
    """Return whether ``zs`` looks like phase data wrapped into ``[-pi, pi]``."""
    return zs.size > 0 and float(np.max(np.abs(zs))) <= np.pi + PHASE_LIKE_TOLERANCE


def recenter_phase_rows(
    zs: npt.NDArray[np.float64], bg_col_fraction: float = 0.25
) -> npt.NDArray[np.float64]:
    """Circularly shift each power row so its off-resonant background sits at 0 rad.

    qubex subtracts each row's median phase. When a narrow frequency window is
    mostly covered by power-broadened peaks, that median lands on the peak and
    inverts the row's background. The quietest columns of the lower-power rows
    are a better background reference, so each row is re-centered on the
    circular mean of those columns instead.

    Data that is not wrapped phase, or has fewer than four columns, is returned
    as an unchanged copy.

    Args:
        zs: 2D phase image of shape ``(n_powers, n_freqs)`` in rad.
        bg_col_fraction: Fraction of frequency columns used as background.

    Returns:
        A new array with each row re-centered and wrapped into ``[-pi, pi]``.
    """
    zs = np.asarray(zs, dtype=np.float64)
    n_rows, n_cols = zs.shape
    if n_cols < 4 or not is_wrapped_phase(zs):
        return zs.copy()

    ref_rows = max(1, (3 * n_rows) // 4)
    col_activity = np.median(np.abs(zs[:ref_rows]), axis=0)
    k = min(n_cols, max(3, round(n_cols * bg_col_fraction)))
    bg_cols = np.argsort(col_activity, kind="stable")[:k]

    offsets = np.angle(np.mean(np.exp(1j * zs[:, bg_cols]), axis=1))
    aligned: npt.NDArray[np.float64] = np.angle(np.exp(1j * (zs - offsets[:, np.newaxis])))
    return aligned


class QubitResponse:
    """Analyzes qubit spectroscopy data to extract frequency information.

    This class processes 2D power-frequency spectroscopy data to identify
    the qubit transition frequencies (f01 and f12) by:
    1. Re-centering wrapped phase rows, then standardizing and binarizing the data
    2. Labeling connected regions
    3. Finding peaks that extend from the bottom (high power)
    4. Identifying f01 as the tallest peak
    5. Identifying f12 based on distance constraints from f01
    """

    def __init__(
        self,
        xs: Sequence[float],
        ys: Sequence[float],
        zs: Sequence[Sequence[float]],
        config: EstimateQubitFrequencyConfig,
        peak_repr_y_strategy: PeakRepresentativeYStrategy | None = None,
    ) -> None:
        self.xs = np.asarray(xs, dtype=np.float64)
        self.ys = np.asarray(ys, dtype=np.float64)
        self.zs = np.asarray(zs, dtype=np.float64)
        self.config = config
        self.peak_repr_y_strategy = peak_repr_y_strategy or FirstPointMeetingWidthFromTipStrategy(
            HorizontalRunLengthEstimator(), min_width=2
        )

        self._validate_input()
        # Peak selection and moments read self.zs, so they see the re-centered phase too.
        self.zs = recenter_phase_rows(self.zs)

    def compute_representative_y(self, target_label: int) -> int:
        """Find the y-row that represents the labelled peak (used for repr_db)."""
        repr_y_min = int(self.zs.shape[0])

        for peak in sorted(self.peaks, key=operator.attrgetter("height"), reverse=True):
            idx_x = peak.x_start
            idx_y = self.zs.shape[0] - peak.height

            if idx_y > repr_y_min:
                break

            label = cast("int", self.zs_labeled[idx_y, idx_x])
            if label != target_label:
                continue

            mask = self.zs_labeled == label
            repr_y = self.peak_repr_y_strategy.compute_representative_y(
                mask=mask,
                tip_x=int(idx_x),
                tip_y=int(idx_y),
            )
            if repr_y < repr_y_min:
                repr_y_min = repr_y

        return repr_y_min

    @functools.cached_property
    def zs_labeled(self) -> npt.NDArray[np.int32]:
        """Get the labeled and binarized data."""
        zs_standardized = self.standardize(self.zs)
        zs_binarized = self.binarize(
            zs_standardized,
            self.config.binarize_threshold_sigma_plus,
            self.config.binarize_threshold_sigma_minus,
        )
        return self.remove_noise(zs_binarized)

    @functools.cached_property
    def f01(self) -> F01Result | None:
        """Detect the f01 (qubit) frequency."""
        idx_max_height = np.argmax(self.heights)
        max_height = self.heights[idx_max_height]
        max_height_db = self.heights_db[idx_max_height]

        if max_height_db < self.config.f01_height_min:
            return None

        idx_y = len(self.zs) - max_height

        candidates = np.where(np.asarray(self.heights) == max_height)[0]
        idx_max = np.argmax(np.abs(self.zs[idx_y, candidates]))
        idx_x = candidates[idx_max]

        frequency = cast("float", self.xs[idx_x])
        label = cast("int", self.zs_labeled[idx_y, idx_x])

        repr_y = self.compute_representative_y(label)
        repr_db = (
            float(self.ys[repr_y]) if repr_y < self.zs.shape[0] else float(self.config.top_power)
        )

        moment = self.compute_moment(self.zs, self.zs_labeled, self.levers, self.y_diffs, label)
        quality_level_idx = np.searchsorted(self.config.f01_moment_thresholds, moment, side="left")
        return F01Result(
            idx_x=int(idx_x),
            idx_y=idx_y,
            frequency=frequency,
            repr_db=repr_db,
            label=label,
            moment=moment,
            quality_level=int(quality_level_idx),
        )

    @functools.cached_property
    def f12(self) -> F12Result | None:
        """Detect the f12 frequency."""
        if self.f01 is None:
            return None

        peaks = [
            peak
            for peak in self.peaks
            if self.config.f12_distance_min
            <= self.f01.frequency - peak.frequency_right
            <= self.config.f12_distance_max
            and peak.height_db >= self.config.f12_height_min
        ]

        if not peaks:
            return None

        max_height = max(peak.height for peak in peaks)
        peaks = [peak for peak in peaks if peak.height == max_height]
        peak = max(peaks, key=lambda p: p.x_end)

        idx_y = self.zs.shape[0] - peak.height
        idx_x = np.argmax(abs(self.zs[idx_y][peak.x_start : peak.x_end])) + peak.x_start
        frequency = cast("float", self.xs[idx_x])

        return F12Result(
            idx_x=int(idx_x),
            idx_y=idx_y,
            frequency=frequency,
        )

    @functools.cached_property
    def peaks(self) -> list[Peak]:
        """Detect all peaks in the data."""
        _peaks: list[Peak] = []
        x_start: int | None = None

        heights_zipped = zip(self.heights, self.heights_db, strict=False)
        heights_chained = itertools.chain([(0, 0.0)], heights_zipped, [(0, 0.0)])
        for x, ((height_prev, height_db_prev), (height, _)) in enumerate(
            itertools.pairwise(heights_chained)
        ):
            if height > height_prev:
                x_start = x

            elif height < height_prev and x_start is not None:
                _peaks.append(
                    Peak(
                        x_start=x_start,
                        x_end=x,
                        height=height_prev,
                        height_db=height_db_prev,
                        frequency_right=self.xs[x - 1],
                    )
                )
                x_start = None

        return _peaks

    @functools.cached_property
    def heights(self) -> npt.NDArray[np.int64]:
        """Compute heights of peaks at each x position (in index units)."""
        m = self.zs_labeled != 0
        first = np.argmax(m, axis=0)
        all_false = ~m.any(axis=0)
        first[all_false] = self.zs_labeled.shape[0]
        result: npt.NDArray[np.int64] = self.zs_labeled.shape[0] - first
        return result

    @functools.cached_property
    def heights_db(self) -> npt.NDArray[np.float64]:
        """Compute heights of peaks at each x position (in dB units)."""
        h_map = np.append(0.0, self.config.top_power - self.ys[::-1])
        return h_map[self.heights]

    @functools.cached_property
    def levers(self) -> npt.NDArray[np.float64]:
        """Compute lever arms for moment calculation."""
        return self.config.top_power - self.ys

    @functools.cached_property
    def y_diffs(self) -> npt.NDArray[np.float64]:
        """Compute y-axis differences for moment calculation."""
        return np.diff(np.append(self.ys, self.config.top_power))

    def _validate_input(self) -> None:
        if self.zs.ndim != 2:
            raise ValueError(f"zs must be 2D, got {self.zs.ndim}D")
        if self.zs.shape != (len(self.ys), len(self.xs)):
            raise ValueError(
                f"shape mismatch: zs{self.zs.shape} vs (len(ys),len(xs))={(len(self.ys), len(self.xs))}"
            )
        if not np.all(np.isfinite(self.zs)):
            raise ValueError("zs contains NaN/Inf")
        if len(self.xs) < 2 or len(self.ys) < 2:
            raise ValueError("xs/ys too short")
        if np.any(np.diff(self.xs) <= 0):
            raise ValueError("xs must be strictly increasing")
        if np.any(np.diff(self.ys) <= 0):
            raise ValueError("ys must be strictly increasing")
        if self.config.top_power <= np.max(self.ys):
            raise ValueError("`top_power` must be greater than the maximum value of ys.")

    @staticmethod
    def compute_moment(
        zs: npt.NDArray[np.float64],
        zs_labeled: npt.NDArray[np.int32],
        levers: npt.NDArray[np.float64],
        y_diffs: npt.NDArray[np.float64],
        label: int,
    ) -> float:
        """Compute the moment of a labeled region.

        The moment is calculated as the sum of (weight * lever * y_diff) for each
        pixel in the labeled region, where:
        - weight: absolute value of the z (phase shift) at that pixel
        - lever: distance from top_power to the y position (in dB)
        - y_diff: the y-axis step size at that position (in dB)
        """
        indices_y, indices_x = np.where(zs_labeled == label)
        weights = np.abs(zs[indices_y, indices_x])
        return float(np.sum(weights * levers[indices_y] * y_diffs[indices_y]))

    @staticmethod
    def standardize(zs: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        """Standardize the data into background-relative sigma units.

        Non-phase data uses the global mean and standard deviation. For wrapped
        phase, a peak covering a large share of a narrow window inflates the
        global std until ``+3 sigma`` exceeds pi, so the scale is capped by a
        robust (MAD-based) sigma around the median. The robust sigma is floored
        at ``MIN_PHASE_ROBUST_SIGMA`` and never exceeds the global std, so weak
        signals keep at least the sensitivity of the plain z-score.
        """
        std = float(zs.std())
        if std < 1e-12:
            raise ValueError("degenerate std")
        center = float(zs.mean())
        scale = std
        if is_wrapped_phase(zs):
            med = float(np.median(zs))
            robust_sigma = 1.4826 * float(np.median(np.abs(zs - med)))
            robust_scale = max(robust_sigma, MIN_PHASE_ROBUST_SIGMA)
            if robust_scale < std:
                center, scale = med, robust_scale
        result: npt.NDArray[np.float64] = (zs - center) / scale
        return result

    @staticmethod
    def binarize(
        zs: npt.NDArray[np.float64],
        threshold_plus: float,
        threshold_minus: float,
    ) -> npt.NDArray[np.int32]:
        """Binarize the data based on thresholds."""
        return np.where((zs > threshold_plus) | (zs < threshold_minus), 1, 0).astype(
            np.int32, copy=False
        )

    @staticmethod
    def remove_noise(zs: npt.NDArray[np.int32]) -> npt.NDArray[np.int32]:
        """Remove noise by keeping only regions connected to the bottom."""
        result = scipy.ndimage.label(zs)
        labeled, _ = cast("tuple[npt.NDArray[np.int32], int]", result)
        objects = scipy.ndimage.find_objects(labeled)
        valid_labels = [
            i + 1 for i, obj in enumerate(objects) if obj is not None and obj[0].stop == zs.shape[0]
        ]
        return labeled * np.isin(labeled, valid_labels).astype(np.int32)


def _retry_trim(
    xs: Sequence[float],
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateQubitFrequencyConfig,
    trim_rows: int = 1,
) -> tuple[
    Sequence[float], Sequence[float], Sequence[Sequence[float]], EstimateQubitFrequencyConfig
]:
    """Drop the highest-power rows and lower top_power to the trim boundary.

    Used to recover from cases where the topmost power rows carry spurious
    noise that prevents f01 detection.
    """
    if trim_rows <= 0:
        raise ValueError("trim_rows must be positive")
    if len(ys) - trim_rows < 2:
        raise ValueError("trim would leave fewer than two y points")

    new_top_power = float(ys[-trim_rows])
    new_ys = list(ys[:-trim_rows])
    new_zs = list(zs[:-trim_rows])
    new_config = EstimateQubitFrequencyConfig(
        binarize_threshold_sigma_plus=config.binarize_threshold_sigma_plus,
        binarize_threshold_sigma_minus=config.binarize_threshold_sigma_minus,
        top_power=new_top_power,
        f01_height_min=config.f01_height_min,
        f01_moment_thresholds=config.f01_moment_thresholds,
        f12_distance_min=config.f12_distance_min,
        f12_distance_max=config.f12_distance_max,
        f12_height_min=config.f12_height_min,
    )
    return xs, new_ys, new_zs, new_config


def estimate_qubit_frequency(
    xs: Sequence[float],
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateQubitFrequencyConfig | None = None,
    retry_with_trim: bool = False,
) -> QubitFrequencyResult:
    """Estimate qubit frequencies from 2D spectroscopy data.

    Args:
        xs: Frequency values (x-axis, in GHz).
        ys: Power values (y-axis, in dB).
        zs: 2D intensity data (power x frequency).
        config: Configuration for the estimation algorithm.
        retry_with_trim: If True and no f01 is detected on the first pass,
            drop the topmost power row (lowering ``top_power`` to that row)
            and try again. If f01 is still not detected, trim one additional
            highest-power row and retry once more.

    Returns:
        QubitFrequencyResult containing f01 and f12 frequency information.
    """
    if config is None:
        config = EstimateQubitFrequencyConfig()

    qubit_response = QubitResponse(xs, ys, zs, config)

    trimmed_rows = 0
    while (
        qubit_response.f01 is None
        and retry_with_trim
        and trimmed_rows < RETRY_TRIM_MAX_ROWS
        and len(ys) >= 3
    ):
        xs, ys, zs, config = _retry_trim(xs, ys, zs, config)
        trimmed_rows += 1
        qubit_response = QubitResponse(xs, ys, zs, config)

    return QubitFrequencyResult(
        f01=qubit_response.f01,
        f12=qubit_response.f12,
    )


def estimate_qubit_frequency_from_figure(
    fig: go.Figure,
    config: EstimateQubitFrequencyConfig | None = None,
    retry_with_trim: bool = False,
) -> QubitFrequencyResult:
    """Estimate qubit frequencies from a plotly figure.

    Args:
        fig: Plotly figure containing the spectroscopy data.
             Expected to have a heatmap trace with x (frequency),
             y (power), and z (intensity) data.
        config: Configuration for the estimation algorithm.
        retry_with_trim: See :func:`estimate_qubit_frequency`.

    Returns:
        QubitFrequencyResult containing f01 and f12 frequency information.
    """
    trace = fig.data[0]
    xs = list(trace.x)
    ys = list(trace.y)
    zs = list(trace.z)

    return estimate_qubit_frequency(xs, ys, zs, config, retry_with_trim=retry_with_trim)


def create_marked_figure(
    fig: go.Figure,
    result: QubitFrequencyResult,
    f01_color: str = "red",
    f12_color: str = "purple",
) -> go.Figure:
    """Create a copy of the figure with frequency markers added.

    When the heatmap holds wrapped phase, the copy shows the absolute
    re-centered phase shift in ``[0, pi]`` so the dispersive shift does not
    render as a phase-wrap checkerboard. The input figure is never modified.

    Args:
        fig: Original plotly figure containing the spectroscopy data.
        result: QubitFrequencyResult containing detected frequencies.
        f01_color: Color for the f01 vertical line.
        f12_color: Color for the f12 vertical line.

    Returns:
        A new figure with markers added.
    """
    import plotly.graph_objects as pgo

    marked_fig = pgo.Figure(fig)
    _show_abs_phase_shift(marked_fig)

    if result.f01 is not None:
        marked_fig.add_vline(
            x=result.f01.frequency,
            line_width=1,
            line_color=f01_color,
            line_dash="dash",
        )
        marked_fig.add_trace(
            pgo.Scatter(
                x=[result.f01.frequency],
                y=[result.f01.repr_db],
                mode="markers",
                marker={"color": f01_color, "size": 8, "symbol": "x"},
                showlegend=False,
            )
        )

    if result.f12 is not None:
        marked_fig.add_vline(
            x=result.f12.frequency,
            line_width=1,
            line_color=f12_color,
            line_dash="dash",
        )

    return marked_fig


def _show_abs_phase_shift(fig: go.Figure) -> None:
    """Replace a wrapped-phase heatmap in ``fig`` with its absolute re-centered shift."""
    if not fig.data or fig.data[0].type != "heatmap" or fig.data[0].z is None:
        return
    trace = fig.data[0]
    try:
        zs = np.asarray(trace.z, dtype=np.float64)
    except (TypeError, ValueError):
        return
    if zs.ndim != 2 or zs.shape[1] == 0 or not np.all(np.isfinite(zs)):
        return
    if not is_wrapped_phase(zs):
        return
    trace.z = np.abs(recenter_phase_rows(zs))
    trace.update(colorbar_title_text=MARKED_FIGURE_COLORBAR_TITLE)


def estimate_and_mark_figure(
    fig: go.Figure,
    config: EstimateQubitFrequencyConfig | None = None,
    retry_with_trim: bool = False,
) -> tuple[go.Figure, QubitFrequencyResult]:
    """Estimate qubit frequencies and create a marked figure.

    Args:
        fig: Plotly figure containing the spectroscopy data.
        config: Configuration for the estimation algorithm.
        retry_with_trim: See :func:`estimate_qubit_frequency`.

    Returns:
        A tuple of (marked_figure, result).
    """
    result = estimate_qubit_frequency_from_figure(fig, config, retry_with_trim=retry_with_trim)
    marked_fig = create_marked_figure(fig, result)

    return marked_fig, result


DEFAULT_COARSE_CONTROL_AMPLITUDE_HEADROOM_DB = 10.0
DEFAULT_MAX_COARSE_CONTROL_AMPLITUDE = 1.0


def compute_coarse_control_amplitude(
    repr_db: float,
    *,
    headroom_db: float = DEFAULT_COARSE_CONTROL_AMPLITUDE_HEADROOM_DB,
    max_amplitude: float = DEFAULT_MAX_COARSE_CONTROL_AMPLITUDE,
) -> tuple[float, float]:
    """Return the coarse control-amplitude seed for an f01 representative power.

    The amplitude at ``repr_db`` is raised by ``headroom_db`` and capped at
    ``max_amplitude``.

    Args:
        repr_db: Representative power (dB) at which the f01 line develops.
        headroom_db: Uplift applied to the raw amplitude.
        max_amplitude: Upper bound of the returned amplitude.

    Returns:
        A tuple of (coarse_control_amplitude, marker_db), where ``marker_db``
        is the amplitude expressed in dB for drawing on the spectroscopy figure.
    """
    raw_amplitude = float(10 ** (repr_db / 20))
    uplifted_amplitude = raw_amplitude * float(10 ** (headroom_db / 20))
    coarse_control_amplitude = min(uplifted_amplitude, max_amplitude)
    marker_db = float(20 * math.log10(coarse_control_amplitude))
    return coarse_control_amplitude, marker_db


def mark_coarse_control_amplitude(
    fig: go.Figure,
    coarse_control_amplitude: float,
    marker_db: float,
) -> go.Figure:
    """Draw the coarse control-amplitude seed as a red dashed horizontal line."""
    fig.add_hline(
        y=marker_db,
        line_width=1,
        line_color="red",
        line_dash="dash",
        annotation_text=f"coarse A = {coarse_control_amplitude:.4f} a.u.",
        annotation_position="top left",
        annotation_font_color="red",
    )
    return fig
