"""Locate readout pulse edges and choose capture delays.

Ported from https://github.com/orangekame3/capture-delay-tools. The edge fit is
implemented here with SciPy instead of sqe-analysis, which requires Python 3.13.

Delays are handled as total nanoseconds on a backend-specific grid:

- QuEL-1 combines ``capture_delay`` in 128 ns blocks (``ndelay``) with
  ``capture_delay_word`` in 8 ns words, restricted to multiples of 4 words. The
  total ``128 * capture_delay + 8 * capture_delay_word`` ns has a 32 ns grid.
- QuEL-3 takes ``capture_delay`` in ns on its 0.8 ns readout sampling grid.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np
from scipy.optimize import least_squares

if TYPE_CHECKING:
    from collections.abc import Sequence

BLOCK_NS = 128.0
WORD_NS = 8.0
WORD_STEP = 4
QUEL1_RESOLUTION_NS = WORD_NS * WORD_STEP
WORDS_PER_BLOCK = int(BLOCK_NS / WORD_NS)
QUEL3_RESOLUTION_NS = 0.8
# Space kept between the pulse and each end of the capture window.
MARGIN_NS = 32.0
# Observations whose pulse midpoints lie within this distance belong together.
CLUSTER_TOLERANCE_NS = BLOCK_NS / 2
# Shortest raw support of a leading transient lobe; glitches are briefer.
LOBE_MIN_NS = 16.0


def total_delay_ns(delay: int, capture_delay_word: int) -> float:
    """Return the combined coarse and word offset in nanoseconds."""
    return delay * BLOCK_NS + capture_delay_word * WORD_NS


def split_total_delay(total_ns: float) -> tuple[int, int]:
    """Split a QuEL-1 total delay on the 32 ns grid into ``(capture_delay, word)``."""
    coarse, word = divmod(round(total_ns / WORD_NS), WORDS_PER_BLOCK)
    return int(coarse), int(word)


@dataclass(frozen=True)
class Waveform:
    """One averaged complex capture, with time measured in nanoseconds."""

    mux: int
    target: str
    total_delay_ns: float
    time_ns: np.ndarray
    iq: np.ndarray
    pulse_duration_ns: float = math.nan
    setting: str = ""

    def __post_init__(self) -> None:
        """Require matching, finite, evenly spaced samples."""
        time = np.asarray(self.time_ns, dtype=float)
        iq = np.asarray(self.iq, dtype=np.complex128)
        if time.ndim != 1 or iq.shape != time.shape or time.size < 2:
            raise ValueError(f"{self.target}: time and IQ must be matching 1D arrays.")
        if not np.all(np.isfinite(time)) or not np.all(np.isfinite(iq)):
            raise ValueError(f"{self.target}: waveform contains non-finite samples.")
        spacing = np.diff(time)
        if not np.all(spacing > 0) or not np.allclose(spacing, spacing[0]):
            raise ValueError(f"{self.target}: time_ns must be increasing and evenly spaced.")
        object.__setattr__(self, "time_ns", time)
        object.__setattr__(self, "iq", iq)

    @property
    def label(self) -> str:
        """Return the delay setting shown in figures."""
        return self.setting or f"{self.total_delay_ns:g} ns"

    @property
    def sampling_period_ns(self) -> float:
        """Return the sample spacing in nanoseconds."""
        return float(self.time_ns[1] - self.time_ns[0])

    @property
    def window_center_ns(self) -> float:
        """Return the center of the capture window."""
        return float(self.time_ns.size * self.sampling_period_ns / 2)


@dataclass(frozen=True)
class EdgeResult:
    """Detected edges of one waveform."""

    waveform: Waveform
    success: bool = False
    rise_ns: float | None = None
    fall_ns: float | None = None
    snr: float | None = None
    edge_kind: str = "none"
    reason: str = "low_contrast"

    @property
    def mux(self) -> int:
        """Return the measured MUX index."""
        return self.waveform.mux

    @property
    def target(self) -> str:
        """Return the captured target label."""
        return self.waveform.target

    @property
    def time_start_ns(self) -> float:
        """Return the first sample time."""
        return float(self.waveform.time_ns[0])

    @property
    def time_stop_ns(self) -> float:
        """Return the last sample time."""
        return float(self.waveform.time_ns[-1])


@dataclass(frozen=True)
class SelectionReport:
    """Delay candidate chosen from a sweep of one MUX."""

    mux: int
    reason: str
    center_ns: float
    selected_total_ns: float | None = None
    estimated_midpoint_ns: float | None = None
    supporting_targets: tuple[str, ...] = ()
    support_points: int = 0
    # The observed rise-to-fall width did not fit the window, so the delay
    # centers the rise plus the nominal readout duration instead; the ring-down
    # tail past the nominal pulse may then be clipped at the window end.
    nominal_duration_fallback: bool = False


@dataclass(frozen=True)
class FinalReport:
    """Delay derived from the verification capture of one MUX."""

    mux: int
    reason: str
    final_total_ns: float | None = None
    predicted_midpoint_ns: float | None = None
    predicted_pre_margin_ns: float | None = None
    predicted_post_margin_ns: float | None = None
    unverified_targets: tuple[str, ...] = field(default_factory=tuple)
    # The post margin is measured to the end of the nominal pulse, not to a
    # falling edge observed in the verification capture.
    nominal_duration_fallback: bool = False


def _logistic(x: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.tanh(0.5 * x))


def _fit_step(time: np.ndarray, amp: np.ndarray) -> tuple[bool, float, float]:
    """Fit one logistic step to the amplitude envelope and return ``(ok, location_ns, snr)``.

    Fitting ``|iq|`` rather than complex ``iq`` makes edge detection immune to
    phase rotation or dispersive phase transients during filter/resonator
    ring-up while preserving the step location. The two real levels are solved
    linearly for each trial location and width, so only those two values are
    optimized nonlinearly.
    """
    dt = float(time[1] - time[0])
    head = max(2, time.size // 8)
    distance = np.abs(amp - amp[:head].mean())
    crossing = np.flatnonzero(distance >= (distance.min() + distance.max()) / 2)
    t0_init = float(time[crossing[0]]) if crossing.size else float(time.mean())

    def levels(params: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        step = _logistic((time - params[0]) / np.exp(params[1]))
        basis = np.column_stack([1.0 - step, step])
        coefficients, *_ = np.linalg.lstsq(basis, amp, rcond=None)
        return coefficients, basis @ coefficients

    def residuals(params: np.ndarray) -> np.ndarray:
        _, model = levels(params)
        return np.asarray(amp - model, dtype=float)

    try:
        fitted = least_squares(
            residuals,
            x0=np.array([t0_init, math.log(dt)]),
            bounds=(
                [float(time[0]), math.log(dt / 10)],
                [float(time[-1]), math.log(time[-1] - time[0])],
            ),
        )
    except (ValueError, np.linalg.LinAlgError):
        return False, math.nan, math.nan
    coefficients, model = levels(fitted.x)
    noise = math.sqrt(float(np.mean((amp - model) ** 2)))
    contrast = float(abs(coefficients[1] - coefficients[0]))
    snr = contrast / max(noise, 1e-12)
    location = float(fitted.x[0])
    # A step pinned to the window boundary has no baseline on one side, e.g. a
    # window opening inside a transient dip, so its location is not an edge.
    inside = bool(time[0] + dt <= location <= time[-1] - dt)
    ok = bool(fitted.success) and inside and math.isfinite(snr)
    return ok, location, snr


def _transient_limits(waveform: Waveform) -> tuple[float, float]:
    """Return the longest transient dip and merged pulse span, in nanoseconds."""
    duration = waveform.pulse_duration_ns
    if math.isfinite(duration) and duration > 0:
        return min(160.0, 0.25 * duration), duration + max(256.0, 0.25 * duration)
    return 128.0, math.inf


def _merge_transient_dips(
    runs: list[tuple[int, int]], waveform: Waveform
) -> list[list[tuple[int, int]]]:
    """Group above-threshold runs separated only by a short transient dip.

    An off-resonant readout tone near a resonator notch rings up with an
    overshoot followed by an interference dip below the 50% threshold before
    settling. Such a dip splits one pulse into several runs, so runs whose gap
    stays short, and whose combined span still fits the readout duration plus
    ring-down, are treated as one pulse. Wider gaps remain separate pulses.
    """
    dt = waveform.sampling_period_ns
    max_dip_ns, max_span_ns = _transient_limits(waveform)
    pulses: list[list[tuple[int, int]]] = []
    for run in runs:
        if pulses:
            previous = pulses[-1]
            gap_ns = (run[0] - previous[-1][1]) * dt
            span_ns = (run[1] - previous[0][0]) * dt
            if gap_ns <= max_dip_ns and span_ns <= max_span_ns:
                previous.append(run)
                continue
        pulses.append([run])
    return pulses


def _leading_lobe(
    smooth: np.ndarray,
    envelope: np.ndarray,
    runs: list[tuple[int, int]],
    waveform: Waveform,
    *,
    low: float,
    contrast: float,
    noise: float,
) -> tuple[int, int] | None:
    """Return a sub-threshold transient lobe just ahead of the pulse, if any.

    A readout tone near a resonator notch can ring up with a leading lobe that
    peaks close to half the plateau, then interferes through a dip before the
    plateau. Depending on noise and the capture delay, the smoothed lobe lands
    just above or just below the 50% threshold, so the coarse run alternates
    between the lobe onset and the dip recovery. Detecting the lobe by its
    shape keeps the arrival on the lobe onset in every capture.

    The lobe must rise well above the baseline, drop into a dip clearly deeper
    than the noise (a monotonic slow ramp has no such drop), stay above a
    quarter of the contrast in the raw envelope for at least ``LOBE_MIN_NS``
    (rejecting short glitches), and sit within the transient-dip and span limits
    used to merge runs. The returned run spans the lobe from its own half-height
    onset until it falls halfway into the dip, so the step fit excludes the dip.
    """
    dt = waveform.sampling_period_ns
    max_dip_ns, max_span_ns = _transient_limits(waveform)
    begin = runs[0][0]
    reach = int(max_dip_ns // dt)
    lo = max(0, begin - 2 * reach)
    if begin - lo < 3:
        return None
    region = smooth[lo:begin]
    drawdown = np.maximum.accumulate(region) - region
    dip = lo + int(np.argmax(drawdown))
    peak = lo + int(np.argmax(smooth[lo:dip])) if dip > lo else dip
    height = float(smooth[peak]) - low
    depth = float(smooth[peak] - smooth[dip])
    if height < 0.25 * contrast or depth < max(0.1 * contrast, 5.0 * noise):
        return None

    onset_level = low + height / 2
    start = peak
    while start > 0 and smooth[start - 1] > onset_level:
        start -= 1
    release_level = (float(smooth[peak]) + float(smooth[dip])) / 2
    end = peak + 1
    while end < dip and smooth[end] >= release_level:
        end += 1
    if (begin - end) * dt > max_dip_ns or (runs[-1][1] - start) * dt > max_span_ns:
        return None
    support = max(3, math.ceil(LOBE_MIN_NS / dt))
    # Count up to the dip: a window opening on the lobe's decay still shows it.
    if np.count_nonzero(envelope[start:dip] > low + 0.25 * contrast) < support:
        return None
    return start, end


def analyze_waveform(waveform: Waveform, *, snr_threshold: float, smoothing: int) -> EdgeResult:
    """Separate the pulse plateau, then fit its rising and falling edges."""
    time, values = waveform.time_ns, waveform.iq
    if time.size < max(16, 2 * smoothing + 1):
        raise ValueError(f"{waveform.target}: insufficient samples for edge analysis.")
    guard = max(3, smoothing)
    envelope = np.abs(values)
    padded = np.pad(envelope, (smoothing // 2, smoothing - 1 - smoothing // 2), mode="edge")
    smooth = np.convolve(padded, np.ones(smoothing) / smoothing, mode="valid")
    # Adjacent differences estimate noise without treating the pulse height as noise.
    differences = np.diff(values)
    mad = [
        float(np.median(np.abs(part - np.median(part))))
        for part in (differences.real, differences.imag)
    ]
    noise = max(math.hypot(*mad) / math.sqrt(2), 1e-12)
    # A centered 1024 ns readout pulse inside a 1152 ns QuEL-1 capture window
    # leaves only ~11% baseline samples (even less after rise/fall ramps), so a
    # 10th-percentile floor lands inside the pulse. Because ``smooth`` is already
    # averaged, the 2nd percentile stays on the quiet baseline without reacting
    # to single-sample noise.
    low, high = np.percentile(smooth, [2, 90])
    contrast = float(high - low)
    if contrast < snr_threshold * noise:
        return EdgeResult(waveform)

    mask = smooth > low + contrast / 2
    boundaries = np.diff(np.r_[False, mask, False].astype(int))
    runs = [
        (int(a), int(b))
        for a, b in zip(
            np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1), strict=True
        )
        # A transient lobe ahead of a dip can shrink below ``guard`` once the
        # full plateau raises the threshold, so keep short runs until merging.
        if b - a >= min(guard, 2)
    ]
    pulses = [
        pulse
        for pulse in _merge_transient_dips(runs, waveform)
        if pulse[-1][1] - pulse[0][0] >= guard
    ]
    if len(pulses) != 1:
        reason = "multiple_pulses" if len(pulses) > 1 else "no_pulse"
        return EdgeResult(waveform, reason=reason)

    runs = pulses[0]
    lobe = _leading_lobe(smooth, envelope, runs, waveform, low=low, contrast=contrast, noise=noise)
    if lobe is not None:
        runs = [lobe, *runs]
    start, stop = runs[0][0], runs[-1][1]
    # A nearby resonator response overshoots each edge (up to ~3x the plateau);
    # clipping those spikes to the plateau keeps them from dominating the
    # step-fit residuals while leaving ordinary rectangular pulses untouched.
    plateau = float(np.median(np.concatenate([smooth[a:b] for a, b in runs])))
    cap = plateau + max(3.0 * noise, 0.1 * contrast)
    amplitude = np.minimum(envelope, cap) if cap > low else envelope
    # Allow edge fitting whenever at least 3 samples remain outside the coarse
    # 50% crossing (24 ns at 8 ns/sample), so slow ring-down tails do not skip
    # fitting when the true fitted edge still clears MARGIN_NS (32 ns).
    edge_guard = 3
    rising, falling = start >= edge_guard, stop <= time.size - edge_guard
    duration = waveform.pulse_duration_ns
    # A resonator overshoot spans several samples well above the plateau, so
    # test the smoothed envelope: single noisy samples on a slow ramp must not
    # pass for one.
    overshoot = bool(smooth[start:stop].max() > plateau + max(5.0 * noise, 0.15 * contrast))
    if rising and falling and overshoot and math.isfinite(duration) and duration > 0:
        # Ring-down only broadens a pulse, so an overshooting run clearly
        # shorter than the readout was cut by a transient dip at the window
        # edge: either the window closes inside the dip after the leading
        # overshoot, or it opens inside the dip and the recovery mimics a
        # rising edge. Without an overshoot a short run is a slow ramp instead.
        dt = waveform.sampling_period_ns
        max_dip_ns, _ = _transient_limits(waveform)
        width_ns = (stop - start) * dt
        if width_ns < duration - max_dip_ns and (time.size - stop) * dt <= max_dip_ns:
            falling = False
        elif width_ns < duration - MARGIN_NS and start * dt <= max_dip_ns:
            rising = False
    edge_kind = (
        "both"
        if rising and falling
        else "rising_only"
        if rising
        else "falling_only"
        if falling
        else "clipped"
    )
    if not rising and not falling:
        return EdgeResult(waveform, edge_kind=edge_kind, reason="no_edges")

    midpoint = (start + stop) // 2
    # Finely sampled captures resolve the edge ramp, so allow a few ns of shape.
    tolerance = max(guard * waveform.sampling_period_ns, 8.0)
    rise = fall = snr = None
    if rising:
        # Keep the internal transient dip out of the step fit.
        end = min(midpoint if falling else time.size, runs[0][1])
        ok, edge, edge_snr = _fit_step(time[:end], amplitude[:end])
        if ok and edge_snr >= snr_threshold and abs(edge - time[start]) <= tolerance:
            rise, snr = edge, edge_snr
    if falling:
        # A recovery from a lobe or dip inside the window would pin the fit at
        # its step, so start past the midpoint. A pulse already on at the
        # window start has no such step and keeps its whole tail in the fit.
        recovery = rising or runs[-1][0] > 0
        begin = max(midpoint, runs[-1][0]) if recovery else 0
        ok, edge, edge_snr = _fit_step(time[begin:], amplitude[begin:])
        if ok and edge_snr >= snr_threshold and abs(edge - time[stop]) <= tolerance:
            fall, snr = edge, edge_snr if snr is None else min(snr, edge_snr)
    success = rise is not None or fall is not None
    return EdgeResult(
        waveform,
        success=success,
        rise_ns=rise,
        fall_ns=fall,
        snr=snr,
        edge_kind=edge_kind,
        reason="ok" if success else "edge_fit_failed",
    )


def analyze_waveforms(
    waveforms: Sequence[Waveform], *, snr_threshold: float = 5.0, smoothing: int = 5
) -> list[EdgeResult]:
    """Locate pulse edges in every waveform."""
    if not waveforms:
        raise ValueError("Measure waveforms before analyzing them.")
    if smoothing < 1 or int(smoothing) != smoothing or snr_threshold <= 0:
        raise ValueError("Smoothing must be a positive integer and SNR must be positive.")
    return [
        analyze_waveform(waveform, snr_threshold=snr_threshold, smoothing=int(smoothing))
        for waveform in waveforms
    ]


def _grid_bounds(
    rises: np.ndarray,
    falls: np.ndarray,
    starts: np.ndarray,
    stops: np.ndarray,
    margin: float,
    resolution: float,
) -> tuple[float, float]:
    """Return the grid delays keeping ``margin`` before and after every pulse."""
    lower = max(0.0, float(np.max(falls - stops + margin)))
    upper = float(np.min(rises - starts - margin))
    lo = math.ceil(round(lower / resolution, 9)) * resolution
    hi = math.floor(round(upper / resolution, 9)) * resolution
    return lo, hi


def min_margin_ns(resolution: float) -> float:
    """Return the smallest margin accepted when the grid cannot keep ``MARGIN_NS``.

    A pulse that fits with ``MARGIN_NS`` on both sides in continuous time can
    still straddle a coarse grid (QuEL-1 steps 32 ns), so half a grid step of
    the margin may be traded for a delay that is representable.
    """
    return max(0.0, MARGIN_NS - resolution / 2)


def _centered_delay(
    rises: np.ndarray,
    falls: np.ndarray,
    starts: np.ndarray,
    stops: np.ndarray,
    center: float,
    resolution: float,
) -> tuple[float | None, str]:
    """Choose the closest feasible grid point to the envelope midpoint."""
    midpoint = (float(np.min(rises)) + float(np.max(falls))) / 2
    ideal = round((midpoint - center) / resolution) * resolution
    lo, hi = _grid_bounds(rises, falls, starts, stops, MARGIN_NS, resolution)
    if hi >= 0 and lo <= hi:
        # Snap again so the float total stays an exact multiple of the grid.
        total = round(min(max(ideal, lo), hi) / resolution) * resolution
        return round(total, 6), "ready"

    lo, hi = _grid_bounds(rises, falls, starts, stops, min_margin_ns(resolution), resolution)
    if hi < 0:
        return None, "insufficient_pre_margin"
    if lo > hi:
        return None, "pulse_does_not_fit"
    pre_limit = float(np.min(rises - starts))
    post_limit = float(np.max(falls - stops))
    candidates = [
        step * resolution for step in range(round(lo / resolution), round(hi / resolution) + 1)
    ]
    total = max(
        candidates,
        key=lambda value: (min(pre_limit - value, value - post_limit), -abs(value - ideal)),
    )
    return round(total, 6), "ready"


def _as_float(value: float | None) -> float:
    """Return a missing edge as NaN so numeric checks can treat both alike."""
    return math.nan if value is None else float(value)


def _valid_duration(duration: float) -> bool:
    """Return whether a nominal pulse duration can bound a pulse."""
    return math.isfinite(duration) and duration > 0


Observation = dict[str, float | str]


def _edge_clear_of_window(result: EdgeResult, edge: float) -> bool:
    """Return whether ``edge`` is detected and keeps a margin from both window ends."""
    margin = max(MARGIN_NS, 3 * result.waveform.sampling_period_ns)
    return (
        math.isfinite(edge)
        and edge - result.time_start_ns >= margin
        and result.time_stop_ns - edge >= margin
    )


def _valid_clusters(rows: list[Observation], key: str) -> list[list[Observation]]:
    """Group observations within ``CLUSTER_TOLERANCE_NS`` seen at two or more delays."""
    clusters: list[list[Observation]] = []
    for row in sorted(rows, key=lambda row: float(row[key])):
        if not clusters or float(row[key]) - float(clusters[-1][0][key]) > CLUSTER_TOLERANCE_NS:
            clusters.append([])
        clusters[-1].append(row)
    # A single capture can alias by whole windows; require two distinct delays.
    return [cluster for cluster in clusters if len({row["offset"] for row in cluster}) >= 2]


def _support(target: str, rows: list[Observation], rise: float, fall: float) -> Observation:
    return {
        "target": target,
        "points": len({row["offset"] for row in rows}),
        "rise": rise,
        "fall": fall,
        "start": max(float(row["start"]) for row in rows),
        "stop": min(float(row["stop"]) for row in rows),
    }


def _median(rows: list[Observation], key: str) -> float:
    return float(np.median([float(row[key]) for row in rows]))


def select_delay(
    results: Sequence[EdgeResult],
    *,
    mux: int,
    center: float,
    resolution_ns: float = QUEL1_RESOLUTION_NS,
) -> SelectionReport:
    """Center the pulse envelope using two consistent observations per target.

    Arrivals (delay + rise) and departures (delay + fall) are clustered
    separately, so ring-down that broadens the pulse beyond its nominal
    duration does not split one pulse into conflicting midpoint estimates.
    """
    group = [result for result in results if result.mux == mux]
    targets = list(dict.fromkeys(result.target for result in group))
    observed_durations: dict[str, float] = {}
    nominal_durations: dict[str, float] = {}
    for target in targets:
        nominal_durations[target] = next(
            result.waveform.pulse_duration_ns for result in group if result.target == target
        )
        measured = [
            float(result.fall_ns) - float(result.rise_ns)
            for result in group
            if result.target == target
            and result.success
            and result.rise_ns is not None
            and result.fall_ns is not None
            and math.isfinite(result.rise_ns)
            and math.isfinite(result.fall_ns)
            and result.fall_ns > result.rise_ns
        ]
        if measured:
            observed_durations[target] = float(np.median(measured))

    arrivals: list[Observation] = []
    departures: list[Observation] = []
    for result in group:
        if not result.success:
            continue
        offset = result.waveform.total_delay_ns
        base: Observation = {
            "target": result.target,
            "offset": offset,
            "start": result.time_start_ns,
            "stop": result.time_stop_ns,
        }
        rise, fall = _as_float(result.rise_ns), _as_float(result.fall_ns)
        # Each edge is judged on its own so a clipped fall does not discard a clean rise.
        if _edge_clear_of_window(result, rise):
            arrivals.append({**base, "edge": offset + rise})
        if _edge_clear_of_window(result, fall):
            departures.append({**base, "edge": offset + fall})

    supported: list[Observation] = []
    # Targets whose rise comes from a cluster of observed arrivals, not from a
    # departure minus a duration.
    observed_rise: set[str] = set()
    ambiguous = False
    for target in targets:
        target_arrivals = [row for row in arrivals if row["target"] == target]
        target_departures = [row for row in departures if row["target"] == target]
        arrival_clusters = _valid_clusters(target_arrivals, "edge")
        departure_clusters = _valid_clusters(target_departures, "edge")
        nominal = nominal_durations[target]
        duration = observed_durations.get(target, nominal)
        inferable = math.isfinite(duration) and duration > 0
        if len(arrival_clusters) > 1 or len(departure_clusters) > 1:
            ambiguous = True
        elif arrival_clusters and departure_clusters:
            rows = arrival_clusters[0] + departure_clusters[0]
            rise = _median(arrival_clusters[0], "edge")
            fall = _median(departure_clusters[0], "edge")
            width = fall - rise
            # A capture holding both edges ties the clusters to one pulse.
            # Otherwise ring-down broadens a pulse by tens of ns, not by half
            # its length, so edges further apart belong to different (aliased)
            # pulses.
            corroborated = bool(
                {row["offset"] for row in arrival_clusters[0]}
                & {row["offset"] for row in departure_clusters[0]}
            )
            if width <= 0 or (
                not corroborated
                and math.isfinite(nominal)
                and nominal > 0
                and not 0.5 * nominal <= width <= 1.5 * nominal
            ):
                ambiguous = True
            else:
                supported.append(_support(target, rows, rise, fall))
                observed_rise.add(target)
        elif arrival_clusters and inferable:
            rise = _median(arrival_clusters[0], "edge")
            supported.append(_support(target, arrival_clusters[0], rise, rise + duration))
            observed_rise.add(target)
        elif departure_clusters and inferable:
            fall = _median(departure_clusters[0], "edge")
            supported.append(_support(target, departure_clusters[0], fall - duration, fall))
        elif not arrival_clusters and not departure_clusters and inferable:
            # Sparse sweeps may see each edge at only one delay; pair them by
            # the midpoint implied by the expected duration instead.
            estimates = [
                {**row, "midpoint": float(row["edge"]) + duration / 2} for row in target_arrivals
            ]
            estimates += [
                {**row, "midpoint": float(row["edge"]) - duration / 2} for row in target_departures
            ]
            clusters = _valid_clusters(estimates, "midpoint")
            if len(clusters) > 1:
                ambiguous = True
            elif clusters:
                midpoint = _median(clusters[0], "midpoint")
                supported.append(
                    _support(target, clusters[0], midpoint - duration / 2, midpoint + duration / 2)
                )

    supporting_targets = tuple(sorted(str(row["target"]) for row in supported))
    support_points = sum(int(row["points"]) for row in supported)
    if ambiguous:
        return SelectionReport(
            mux=mux,
            reason="conflicting_candidates",
            center_ns=center,
            supporting_targets=supporting_targets,
            support_points=support_points,
        )
    if not targets or len(supported) != len(targets):
        return SelectionReport(
            mux=mux,
            reason="insufficient_support",
            center_ns=center,
            supporting_targets=supporting_targets,
            support_points=support_points,
        )

    rises = np.array([float(row["rise"]) for row in supported])
    falls = np.array([float(row["fall"]) for row in supported])
    starts = np.array([float(row["start"]) for row in supported])
    stops = np.array([float(row["stop"]) for row in supported])
    total, reason = _centered_delay(rises, falls, starts, stops, center, resolution_ns)
    fallback = False
    nominals = np.array([nominal_durations[str(row["target"])] for row in supported])
    if (
        reason == "pulse_does_not_fit"
        and all(str(row["target"]) in observed_rise for row in supported)
        and all(_valid_duration(float(nominal)) for nominal in nominals)
    ):
        # Ring-down only delays the falling edge, so a clean rise plus the
        # nominal readout duration still bounds the driven pulse. A fall minus
        # the duration is never used: the ring-down would clip the pulse onset.
        nominal_falls = rises + nominals
        total, reason = _centered_delay(rises, nominal_falls, starts, stops, center, resolution_ns)
        if total is not None:
            falls, fallback = nominal_falls, True
    estimated_midpoint = (float(rises.min()) + float(falls.max())) / 2
    if total is None:
        return SelectionReport(
            mux=mux,
            reason=reason,
            center_ns=center,
            estimated_midpoint_ns=estimated_midpoint,
            supporting_targets=supporting_targets,
            support_points=support_points,
        )
    return SelectionReport(
        mux=mux,
        reason="selected",
        center_ns=center,
        selected_total_ns=total,
        estimated_midpoint_ns=estimated_midpoint,
        supporting_targets=supporting_targets,
        support_points=support_points,
        nominal_duration_fallback=fallback,
    )


def finalize_delay(
    results: Sequence[EdgeResult],
    selection: SelectionReport,
    *,
    center: float,
    resolution_ns: float = QUEL1_RESOLUTION_NS,
) -> FinalReport:
    """Choose a delay containing every verified pulse with 32 ns margins.

    When the delay grid cannot keep 32 ns on both sides, margins down to half a
    grid step less are accepted; see ``min_margin_ns``. When ``selection`` fell
    back to the nominal duration, a verified rise plus the nominal duration
    stands in for a falling edge that ring-down pushes past the window end.
    """
    mux = selection.mux
    selected = _as_float(selection.selected_total_ns)
    group = [
        result
        for result in results
        if result.mux == mux and math.isclose(result.waveform.total_delay_ns, selected)
    ]
    good = [
        result for result in group if result.success and math.isfinite(_as_float(result.rise_ns))
    ]
    good_targets = {result.target for result in good}
    required = set(selection.supporting_targets) | {result.target for result in group}
    unverified = tuple(sorted({result.target for result in group} - good_targets))
    if not good or not required.issubset(good_targets):
        return FinalReport(mux=mux, reason="verification_failed", unverified_targets=unverified)
    rise = np.array([_as_float(result.rise_ns) for result in good])
    fall = np.array([_as_float(result.fall_ns) for result in good])
    nominals = np.array([result.waveform.pulse_duration_ns for result in good])
    # Only a selection that already fell back to the nominal duration may
    # verify a pulse whose ring-down runs past the window end.
    use_nominal = selection.nominal_duration_fallback and all(
        _valid_duration(float(nominal)) for nominal in nominals
    )
    missing_fall = ~np.isfinite(fall)
    if np.any(missing_fall):
        if not use_nominal:
            return FinalReport(
                mux=mux, reason="missing_falling_edge", unverified_targets=unverified
            )
        fall = np.where(missing_fall, rise + nominals, fall)
    fallback = bool(np.any(missing_fall))
    all_nominal = bool(np.all(missing_fall))

    starts = np.array([result.time_start_ns for result in good])
    stops = np.array([result.time_stop_ns for result in good])
    if np.any(rise < starts) or np.any(fall <= rise) or np.any(fall > stops):
        return FinalReport(mux=mux, reason="invalid_pulse_bounds", unverified_targets=unverified)

    offsets = np.array([result.waveform.total_delay_ns for result in good])
    arrivals, departures = offsets + rise, offsets + fall
    total, reason = _centered_delay(arrivals, departures, starts, stops, center, resolution_ns)
    if total is None and reason == "pulse_does_not_fit" and use_nominal and not all_nominal:
        # The verification still saw a broadened fall inside the window for at
        # least one target, so bound every target by its nominal duration.
        departures = arrivals + nominals
        total, reason = _centered_delay(arrivals, departures, starts, stops, center, resolution_ns)
        fallback = True
    if total is None:
        return FinalReport(mux=mux, reason=reason, unverified_targets=unverified)

    predicted_rises, predicted_falls = arrivals - total, departures - total
    pre_margin = float((predicted_rises - starts).min())
    post_margin = float((stops - predicted_falls).min())
    # The grid bounds already keep the margin; allow only floating-point error.
    min_margin = min_margin_ns(resolution_ns) - 1e-6
    if total < 0 or pre_margin < min_margin:
        reason = "insufficient_pre_margin"
    elif post_margin < min_margin:
        reason = "insufficient_post_margin"
    return FinalReport(
        mux=mux,
        reason=reason,
        final_total_ns=total if reason == "ready" else None,
        predicted_midpoint_ns=float((predicted_rises.min() + predicted_falls.max()) / 2),
        predicted_pre_margin_ns=pre_margin,
        predicted_post_margin_ns=post_margin,
        unverified_targets=unverified,
        nominal_duration_fallback=fallback,
    )
