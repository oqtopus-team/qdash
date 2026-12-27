"""Readout-band multiplexed adaptive chevron (temporary QDash-side shim).

Qubex's ``estimate_qubit_frequency_from_chevron_adaptive``
(``qubex/contrib/experiment/chevron_matched_transform.py``) measures one target
at a time. ``multiplexed_adaptive_chevron`` measures the qubits of one
readout-band group (see ``group_qubits_by_readout_band``) at once and keeps
Qubex's math: the same search, side-band and final axes, the same PCA
projection, matched-transform analysis, amplitude rescaling and return payload.
It reuses the Qubex module's helpers, including private ones, so the analysis
cannot drift from Qubex.

The measurement uses ``exp.measurement_service.sweep_parameter`` over pulse
duration for each detuning, with every drive shifted by the detuning through
``exp.ctx.modified_frequencies``, and centers the readout carriers of the group
with ``centered_readout_group``. Control carriers stay where the caller put
them, as with the Qubex function.

Temporary bridge: replace this module with a native multi-target adaptive
chevron once one is upstreamed into Qubex. Its only call site is
``CheckAdaptiveChevron`` with ``multiplex_qubits=True``.
"""

from __future__ import annotations

import math
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import numpy as np
from qubex.contrib.experiment.chevron_matched_transform import (
    _combine_chevron_measurements,
    _make_adaptive_search_ranges,
    _make_chevron_figure,
    _project_chevron_raw_data,
    _split_unmeasured_detuning_side_bands,
    analyze_chevron_matched_transform,
)
from qubex.experiment.experiment_constants import DEFAULT_INTERVAL, DEFAULT_SHOTS
from qubex.experiment.models.result import Result
from qxpulse import Rect

from qdash_qubex.tasks._multiplexed.sweep import (
    DEFAULT_MAX_READOUT_SPAN_GHZ,
    centered_readout_group,
    group_qubits_by_readout_band,
    validated_mux_units,
)
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    managed_modified_frequencies,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

# Mirrors of the Qubex estimate_qubit_frequency_from_chevron_adaptive defaults.
# Keep them in step with Qubex until this shim is upstreamed.
DEFAULT_CHEVRON_SEARCH_DETUNING_WIDTH = 0.2
DEFAULT_CHEVRON_SEARCH_DURATION_MAX = 400.0
DEFAULT_CHEVRON_SEARCH_DETUNING_POINTS_PER_HALF = 20
DEFAULT_CHEVRON_SEARCH_DURATION_POINTS = 15
DEFAULT_CHEVRON_SEARCH_DURATION_ALPHA = 1.5
DEFAULT_CHEVRON_PEAK_BACKGROUND_RMS_THRESHOLD = 8.0
DEFAULT_CHEVRON_TARGET_OMEGA_RABI = 0.0125
DEFAULT_CHEVRON_AMPLITUDE_SCALE_BOUNDS = (0.1, 10.0)
DEFAULT_CHEVRON_FINAL_QUADRATIC_WINDOW = 3
DEFAULT_CHEVRON_BACKGROUND_RADIUS = 32
CHEVRON_SEARCH_QUADRATIC_WINDOW = 2
CHEVRON_OMEGA_Q_POINTS = 1024
_MIN_OMEGA_RABI = 1e-12


@dataclass(frozen=True)
class AdaptiveChevronSettings:
    """Optional adaptive chevron settings; ``None`` axes use Qubex's defaults.

    Field meanings match the keyword arguments of Qubex
    ``estimate_qubit_frequency_from_chevron_adaptive``. Frequencies are in GHz
    and durations in ns.
    """

    search_detuning_width: float = DEFAULT_CHEVRON_SEARCH_DETUNING_WIDTH
    search_duration_max: float = DEFAULT_CHEVRON_SEARCH_DURATION_MAX
    search_detuning_points_per_half: int = DEFAULT_CHEVRON_SEARCH_DETUNING_POINTS_PER_HALF
    search_duration_points: int = DEFAULT_CHEVRON_SEARCH_DURATION_POINTS
    search_duration_alpha: float = DEFAULT_CHEVRON_SEARCH_DURATION_ALPHA
    peak_background_rms_threshold: float = DEFAULT_CHEVRON_PEAK_BACKGROUND_RMS_THRESHOLD
    final_detuning_range: Sequence[float] | np.ndarray | None = None
    final_time_range: Sequence[float] | np.ndarray | None = None
    omega_rabi_range: Sequence[float] | np.ndarray | None = None
    target_omega_rabi: float = DEFAULT_CHEVRON_TARGET_OMEGA_RABI
    target_amplitude_scale_bounds: tuple[float, float] = DEFAULT_CHEVRON_AMPLITUDE_SCALE_BOUNDS
    final_quadratic_window: int = DEFAULT_CHEVRON_FINAL_QUADRATIC_WINDOW
    background_radius: int = DEFAULT_CHEVRON_BACKGROUND_RADIUS


@dataclass(frozen=True)
class _ChevronPlan:
    """Validated axes and acquisition settings shared by every readout group."""

    settings: AdaptiveChevronSettings
    search_detuning_range: np.ndarray
    search_time_range: np.ndarray
    extended_detuning_range: np.ndarray
    final_detuning_range: np.ndarray
    final_time_range: np.ndarray
    omega_rabi_range: np.ndarray
    scale_bounds: tuple[float, float]
    n_shots: int
    search_n_shots: int
    shot_interval: float
    plot: bool
    save_image: bool


def _axis(values: Sequence[float] | np.ndarray | None, default: np.ndarray) -> np.ndarray:
    return np.asarray(default if values is None else values, dtype=float)


def _chevron_plan(
    settings: AdaptiveChevronSettings,
    *,
    n_shots: int | None,
    search_n_shots: int | None,
    shot_interval: float | None,
    plot: bool,
    save_image: bool,
) -> _ChevronPlan:
    """Resolve the axes, and reject the settings, as Qubex does."""
    positive = {
        "search_detuning_width": settings.search_detuning_width,
        "search_duration_max": settings.search_duration_max,
        "search_detuning_points_per_half": settings.search_detuning_points_per_half,
        "search_duration_points": settings.search_duration_points,
        "search_duration_alpha": settings.search_duration_alpha,
    }
    for name, value in positive.items():
        if value <= 0:
            raise ValueError(f"{name} must be positive.")
    if len(settings.target_amplitude_scale_bounds) != 2:
        raise ValueError("target_amplitude_scale_bounds must contain two values.")
    scale_min, scale_max = (float(bound) for bound in settings.target_amplitude_scale_bounds)
    if scale_min <= 0 or scale_max <= 0:
        raise ValueError("target_amplitude_scale_bounds must be positive.")
    if scale_min > scale_max:
        raise ValueError(
            "target_amplitude_scale_bounds lower bound must be less than or equal to upper bound."
        )
    final_time_range = _axis(settings.final_time_range, np.linspace(0, 250, 26))
    if final_time_range.size < 2:
        raise ValueError("final_time_range must contain at least two points.")

    width = float(settings.search_detuning_width)
    points_per_half = int(settings.search_detuning_points_per_half)
    search_detuning_range, search_time_range = _make_adaptive_search_ranges(
        detuning_width=width,
        detuning_points_per_half=points_per_half,
        duration_max=float(settings.search_duration_max),
        duration_points=int(settings.search_duration_points),
        duration_alpha=float(settings.search_duration_alpha),
    )
    shots = max(1, DEFAULT_SHOTS // 4) if n_shots is None else int(n_shots)
    return _ChevronPlan(
        settings=settings,
        search_detuning_range=search_detuning_range,
        search_time_range=search_time_range,
        extended_detuning_range=np.linspace(-width, width, 4 * points_per_half + 1),
        final_detuning_range=_axis(settings.final_detuning_range, np.linspace(-0.05, 0.05, 41)),
        final_time_range=final_time_range,
        omega_rabi_range=_axis(
            settings.omega_rabi_range, 0.1 * (10 ** np.linspace(0, 1, 256) - 1) / 9
        ),
        scale_bounds=(scale_min, scale_max),
        n_shots=shots,
        search_n_shots=shots if search_n_shots is None else int(search_n_shots),
        shot_interval=float(DEFAULT_INTERVAL if shot_interval is None else shot_interval),
        plot=plot,
        save_image=save_image,
    )


@contextmanager
def temporary_readout_amplitudes(
    exp: Any, amplitudes: Mapping[str, float]
) -> Generator[None, None, None]:
    """Set ``exp.params.readout_amplitude`` for each qubit and restore it on exit."""
    store = exp.params.readout_amplitude
    originals = {label: (label in store, store.get(label)) for label in amplitudes}
    try:
        for label, amplitude in amplitudes.items():
            store[label] = float(amplitude)
        yield
    finally:
        for label, (present, original) in originals.items():
            if present:
                store[label] = original
            else:
                store.pop(label, None)


def _measure_raw(
    exp: Any,
    frequencies: Mapping[str, float],
    amplitudes: Mapping[str, float],
    readout_frequencies: Mapping[str, float],
    detuning_range: np.ndarray,
    time_range: np.ndarray,
    *,
    n_shots: int,
    shot_interval: float,
) -> dict[str, np.ndarray]:
    """Drive every qubit of ``frequencies`` at once and return each qubit's IQ data.

    Each detuning is one ``sweep_parameter`` over ``time_range`` with every drive
    shifted by that detuning, so a qubit's data has Qubex's
    ``(len(detuning_range), len(time_range))`` shape. Each qubit is read out at
    ``readout_frequencies[f"R{qubit}"]``.
    """
    labels = list(frequencies)
    rows: dict[str, list[np.ndarray]] = {label: [] for label in labels}

    def sequence(duration: float) -> dict[str, Rect]:
        return {label: Rect(duration=duration, amplitude=amplitudes[label]) for label in labels}

    for detuning in detuning_range:
        drive = {label: frequencies[label] + float(detuning) for label in labels}
        readout = {f"R{label}": readout_frequencies[f"R{label}"] for label in labels}
        with (
            guard_quel3_execution("an adaptive chevron sweep"),
            managed_modified_frequencies(
                exp.ctx, {**drive, **readout}, context="an adaptive chevron sweep"
            ),
        ):
            sweep = exp.measurement_service.sweep_parameter(
                sequence=sequence,
                sweep_range=time_range,
                n_shots=n_shots,
                shot_interval=shot_interval,
                plot=False,
            )
        for label in labels:
            rows[label].append(np.asarray(sweep.data[label].data, dtype=np.complex128))
    return {label: np.vstack(label_rows) for label, label_rows in rows.items()}


def _chevron_result(
    target: str,
    raw_data: np.ndarray,
    *,
    detuning_range: np.ndarray,
    time_range: np.ndarray,
    frequency: float,
    amplitude: float,
    plot: bool,
    save_image: bool,
) -> Result:
    """The ``measure_chevron_pattern`` result of one qubit's raw IQ data."""
    chevron_data = _project_chevron_raw_data(raw_data)
    figure = _make_chevron_figure(
        target=target,
        detuning_range=detuning_range,
        time_range=time_range,
        chevron_data=chevron_data,
        frequency=frequency,
        amplitude=amplitude,
        title="Chevron pattern",
    )
    if plot:
        figure.show()
    if save_image:
        from qubex import visualization

        visualization.save_figure(figure, name=f"chevron_pattern_{target}", width=600, height=400)
    return Result(
        data={
            "time_range": time_range,
            "detuning_range": detuning_range,
            "frequency": frequency,
            "amplitude": amplitude,
            "raw_data": raw_data,
            "chevron_data": chevron_data,
        },
        figure=figure,
    )


def _analyze(
    measurement: Result,
    target: str,
    plan: _ChevronPlan,
    *,
    detuning_range: np.ndarray,
    quadratic_window: int,
    save_image: bool,
) -> Result:
    """Matched-transform analysis over twice the measured detuning span, as Qubex does."""
    frequency = float(_payload(measurement)["frequency"])
    omega_q_range = np.linspace(
        frequency + 2 * np.min(detuning_range),
        frequency + 2 * np.max(detuning_range),
        CHEVRON_OMEGA_Q_POINTS,
    )
    return analyze_chevron_matched_transform(
        measurement,
        target,
        omega_q_range=omega_q_range,
        omega_rabi_range=plan.omega_rabi_range,
        refine_peak_quadratic=True,
        quadratic_window=quadratic_window,
        background_radius=plan.settings.background_radius,
        plot=plan.plot,
        save_image=save_image,
    )


def _payload(result: Result) -> dict[str, Any]:
    """A Qubex result's payload, whose values are untyped NumPy and Python objects."""
    return cast("dict[str, Any]", result.data)


def _capped_scale_bounds(
    scale_bounds: tuple[float, float], amplitude: float
) -> tuple[float, float]:
    """``scale_bounds`` capped so ``amplitude`` rescaled by them stays within full scale.

    Qubex multiplies the search amplitude by the clipped scale without capping it at
    1.0, so a saturated seed scaled up makes the final Rect pulse raise "magnitude of
    iq signal must not exceed 1". Same cap as
    ``CheckAdaptiveChevron._target_amplitude_scale_bounds``, applied per qubit because
    the qubits of one readout group can have different seed amplitudes.
    """
    if not amplitude > 0.0:
        raise ValueError(f"control amplitude must be positive: {amplitude}")
    min_bound, max_bound = scale_bounds
    max_scale = min(max_bound, 1.0 / amplitude)
    # Keep the product at or below 1.0 even if rounding of 1.0 / a would overshoot it.
    if amplitude * max_scale > 1.0:
        max_scale = math.nextafter(max_scale, 0.0)
    return min(min_bound, max_scale), max_scale


def _amplitude_scale(plan: _ChevronPlan, omega_rabi: float, bounds: tuple[float, float]) -> float:
    target = plan.settings.target_omega_rabi
    return float(np.clip(target / max(omega_rabi, _MIN_OMEGA_RABI), *bounds))


class _GroupRun:
    """The search, side-band and final stages of one readout group, in Qubex's order."""

    def __init__(
        self,
        exp: Any,
        plan: _ChevronPlan,
        readout_frequencies: Mapping[str, float],
        output: dict[str, dict[str, Any]],
    ) -> None:
        self.exp = exp
        self.plan = plan
        self.readout_frequencies = {
            f"R{label}": frequency for label, frequency in readout_frequencies.items()
        }
        self.output = output

    def measure(
        self,
        frequencies: Mapping[str, float],
        amplitudes: Mapping[str, float],
        detuning_range: np.ndarray,
        time_range: np.ndarray,
        *,
        n_shots: int,
        plot: bool,
        save_image: bool,
    ) -> dict[str, Result]:
        raw = _measure_raw(
            self.exp,
            frequencies,
            amplitudes,
            self.readout_frequencies,
            detuning_range,
            time_range,
            n_shots=n_shots,
            shot_interval=self.plan.shot_interval,
        )
        return {
            label: _chevron_result(
                label,
                raw[label],
                detuning_range=detuning_range,
                time_range=time_range,
                frequency=frequencies[label],
                amplitude=amplitudes[label],
                plot=plot,
                save_image=save_image,
            )
            for label in frequencies
        }

    def search(
        self, frequencies: dict[str, float], amplitudes: dict[str, float]
    ) -> tuple[dict[str, Result], dict[str, Result], list[str]]:
        """Coarse search for every qubit, side bands only for qubits with a weak peak."""
        plan = self.plan
        measurements = self.measure(
            frequencies,
            amplitudes,
            plan.search_detuning_range,
            plan.search_time_range,
            n_shots=plan.search_n_shots,
            plot=plan.plot,
            save_image=False,
        )
        analyses = {
            label: _analyze(
                measurement,
                label,
                plan,
                detuning_range=plan.search_detuning_range,
                quadratic_window=CHEVRON_SEARCH_QUADRATIC_WINDOW,
                save_image=False,
            )
            for label, measurement in measurements.items()
        }
        threshold = plan.settings.peak_background_rms_threshold
        weak = [
            label
            for label, analysis in analyses.items()
            if _payload(analysis)["peak_background_rms_ratio"] < threshold
        ]
        if not weak:
            return measurements, analyses, weak

        side_bands = _split_unmeasured_detuning_side_bands(
            measured_detuning_range=plan.search_detuning_range,
            extended_detuning_range=plan.extended_detuning_range,
        )
        sides = [
            self.measure(
                {label: frequencies[label] for label in weak},
                amplitudes,
                side_band,
                plan.search_time_range,
                n_shots=plan.search_n_shots,
                plot=False,
                save_image=False,
            )
            for side_band in side_bands
        ]
        for label in weak:
            measurements[label] = _combine_chevron_measurements(
                [measurements[label], *(side[label] for side in sides)],
                target=label,
                frequency=frequencies[label],
                amplitude=amplitudes[label],
                plot=plan.plot,
                save_image=False,
            )
            analyses[label] = _analyze(
                measurements[label],
                label,
                plan,
                detuning_range=plan.extended_detuning_range,
                quadratic_window=CHEVRON_SEARCH_QUADRATIC_WINDOW,
                save_image=False,
            )
        return measurements, analyses, weak

    def run(self, frequencies: dict[str, float], amplitudes: dict[str, float]) -> None:
        plan = self.plan
        output = self.output
        measurements, analyses, weak = self.search(frequencies, amplitudes)

        # Qubex applies one pair of bounds to both rescales; each qubit gets its own.
        bounds = {
            label: _capped_scale_bounds(plan.scale_bounds, amplitude)
            for label, amplitude in amplitudes.items()
        }
        final_frequencies: dict[str, float] = {}
        final_amplitudes: dict[str, float] = {}
        for label, analysis in analyses.items():
            search = _payload(analysis)
            scale = _amplitude_scale(plan, search["omega_rabi"], bounds[label])
            final_frequencies[label] = search["omega_q"]
            final_amplitudes[label] = amplitudes[label] * scale
            measured = _payload(measurements[label])
            output["search_results"][label] = {
                "omega_q": search["omega_q"],
                "omega_rabi": search["omega_rabi"],
                "peak_background_rms_ratio": search["peak_background_rms_ratio"],
                "frequency_used": frequencies[label],
                "amplitude_used": amplitudes[label],
                "scale": scale,
                "extended": label in weak,
                "detuning_range": measured["detuning_range"],
                "time_range": measured["time_range"],
                "chevron_data": measured["chevron_data"],
                "transform": search["transform"],
            }
            output["figures"][f"{label}_search_measurement"] = measurements[label].figure
            output["figures"][f"{label}_search_transform"] = analysis.figure

        finals = self.measure(
            final_frequencies,
            final_amplitudes,
            plan.final_detuning_range,
            plan.final_time_range,
            n_shots=plan.n_shots,
            plot=plan.plot,
            save_image=plan.save_image,
        )
        for label, measurement in finals.items():
            analysis = _analyze(
                measurement,
                label,
                plan,
                detuning_range=plan.final_detuning_range,
                quadratic_window=plan.settings.final_quadratic_window,
                save_image=plan.save_image,
            )
            final = _payload(analysis)
            output["results"][label] = {
                "omega_q": final["omega_q"],
                "omega_rabi": final["omega_rabi"],
                "peak_background_rms_ratio": final["peak_background_rms_ratio"],
                "frequency_used": final_frequencies[label],
                "amplitude_used": final_amplitudes[label],
                "chevron_data": _payload(measurement)["chevron_data"],
                "transform": final["transform"],
            }
            output["resonant_frequencies"][label] = final["omega_q"]
            output["target_amplitudes"][label] = final_amplitudes[label] * _amplitude_scale(
                plan, final["omega_rabi"], bounds[label]
            )
            output["peak_background_rms_ratios"][label] = final["peak_background_rms_ratio"]
            output["figures"][f"{label}_measurement"] = measurement.figure
            output["figures"][f"{label}_transform"] = analysis.figure


def multiplexed_adaptive_chevron(
    exp: Any,
    targets: Sequence[str],
    *,
    frequencies: Mapping[str, float],
    amplitudes: Mapping[str, float],
    readout_frequencies: Mapping[str, float],
    readout_amplitudes: Mapping[str, float],
    mux_slots: Mapping[str, int] | None = None,
    max_readout_span_ghz: float = DEFAULT_MAX_READOUT_SPAN_GHZ,
    allow_adjacent: bool = False,
    n_shots: int | None = None,
    search_n_shots: int | None = None,
    shot_interval: float | None = None,
    plot: bool = False,
    save_image: bool = False,
    settings: AdaptiveChevronSettings | None = None,
    mux_units: Sequence[Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Run Qubex's adaptive chevron over one or more MUXes, a readout group at a time.

    The qubits are grouped with ``group_qubits_by_readout_band``. For each group,
    the readout amplitudes are set and the group's readout carriers are centered
    at ``(min + max) / 2`` of its readout frequencies; both are restored when the
    group ends. The coarse search measures every qubit of the group at once; the
    side-band extension measures, again at once, only the qubits whose search
    peak/background-RMS ratio is below ``peak_background_rms_threshold``; the
    final chevron of every qubit uses its search frequency and rescaled amplitude.
    Each qubit's rescale bounds are ``target_amplitude_scale_bounds`` capped so its
    seed amplitude times the upper bound stays within 1.0.
    A group of one qubit measures exactly what Qubex measures for that qubit when
    Qubex is given the same capped bounds.

    With ``mux_units``, the targets span several MUXes: each MUX is grouped on
    its own, and wave ``w`` measures readout group ``w`` of every MUX together,
    each group centering its own readout carriers. Every stage of a wave (the
    search, the side-band extension of its weak qubits and the final chevron)
    then runs once for all the wave's qubits. One MUX alone measures exactly as
    without ``mux_units``.

    Shim: replaces a native multi-target
    ``estimate_qubit_frequency_from_chevron_adaptive`` until one exists in Qubex.

    Args:
        exp: Qubex experiment.
        targets: Qubit labels of one MUX.
        frequencies: Initial drive frequency in GHz of each target.
        amplitudes: Initial drive amplitude of each target.
        readout_frequencies: Readout frequency in GHz of each target.
        readout_amplitudes: Readout amplitude of each target.
        mux_slots: Local MUX slot (0-3) of each target; see
            ``group_qubits_by_readout_band``.
        max_readout_span_ghz: Widest readout band read out at once.
        allow_adjacent: Whether qubits outside the diagonal MUX partition may pair.
        n_shots: Shots of the final chevron; ``None`` uses Qubex's default.
        search_n_shots: Shots of the search chevrons; ``None`` uses ``n_shots``.
        shot_interval: Interval between shots in ns; ``None`` uses Qubex's default.
        plot: Whether to show the figures.
        save_image: Whether to save the final figures.
        settings: Adaptive chevron settings; ``None`` uses Qubex's defaults.
        mux_units: The targets of each MUX, covering ``targets`` exactly once, to
            measure several MUXes in waves; ``None`` treats ``targets`` as one MUX.

    Returns:
        The ``data`` payload of Qubex ``estimate_qubit_frequency_from_chevron_adaptive``
        for every target (``results``, ``time_range``, ``detuning_range``,
        ``resonant_frequencies``, ``target_amplitudes``,
        ``peak_background_rms_ratios``, ``search_results``), its ``figures`` keyed
        as Qubex keys them, and ``readout_groups``, the measured groups in order
        (each MUX's groups of a wave, wave after wave).

    Raises:
        ValueError: If ``targets`` is empty or repeats a label, a target lacks an
            input, an amplitude is not positive, a setting is invalid, or
            ``mux_units`` does not cover ``targets`` exactly once.
    """
    labels = list(targets)
    if not labels:
        raise ValueError("multiplexed_adaptive_chevron needs at least one target")
    if len(set(labels)) != len(labels):
        raise ValueError(f"targets must be distinct, got {labels}")
    inputs = {
        "frequencies": frequencies,
        "amplitudes": amplitudes,
        "readout_frequencies": readout_frequencies,
        "readout_amplitudes": readout_amplitudes,
    }
    for name, values in inputs.items():
        missing = [label for label in labels if label not in values]
        if missing:
            raise ValueError(f"{name} has no value for {missing}")
    # Reject before measuring; the rescale bounds need a positive seed amplitude.
    non_positive = [label for label in labels if not float(amplitudes[label]) > 0.0]
    if non_positive:
        raise ValueError(f"amplitudes must be positive, got non-positive for {non_positive}")
    plan = _chevron_plan(
        settings or AdaptiveChevronSettings(),
        n_shots=n_shots,
        search_n_shots=search_n_shots,
        shot_interval=shot_interval,
        plot=plot,
        save_image=save_image,
    )
    units = [labels] if mux_units is None else validated_mux_units(labels, mux_units)
    per_mux_groups = [
        group_qubits_by_readout_band(
            {label: readout_frequencies[label] for label in unit},
            mux_slots=_unit_slots(unit, mux_slots, single_mux=mux_units is None),
            max_span_ghz=max_readout_span_ghz,
            allow_adjacent=allow_adjacent,
            readout_amplitudes={label: readout_amplitudes[label] for label in unit},
        )
        for unit in units
    ]

    output: dict[str, dict[str, Any]] = {
        key: {}
        for key in (
            "results",
            "search_results",
            "resonant_frequencies",
            "target_amplitudes",
            "peak_background_rms_ratios",
            "figures",
        )
    }
    readout_groups: list[list[str]] = []
    for wave in range(max(len(groups) for groups in per_mux_groups)):
        wave_groups = [groups[wave] for groups in per_mux_groups if wave < len(groups)]
        wave_labels = [label for group in wave_groups for label in group]
        with ExitStack() as stack:
            stack.enter_context(
                temporary_readout_amplitudes(
                    exp, {label: readout_amplitudes[label] for label in wave_labels}
                )
            )
            for group in wave_groups:
                group_readouts = [float(readout_frequencies[label]) for label in group]
                center = (min(group_readouts) + max(group_readouts)) / 2
                stack.enter_context(
                    centered_readout_group(exp, [f"R{label}" for label in group], center)
                )
            _GroupRun(
                exp,
                plan,
                {label: float(readout_frequencies[label]) for label in wave_labels},
                output,
            ).run(
                {label: float(frequencies[label]) for label in wave_labels},
                {label: float(amplitudes[label]) for label in wave_labels},
            )
        readout_groups.extend(wave_groups)
    return {
        **output,
        "time_range": plan.final_time_range,
        "detuning_range": plan.final_detuning_range,
        "readout_groups": readout_groups,
    }


def _unit_slots(
    unit: Sequence[str], mux_slots: Mapping[str, int] | None, *, single_mux: bool
) -> dict[str, int] | None:
    """The MUX slots of one unit's targets; ``None`` when they are not all known.

    Without ``mux_units`` every target must have a slot, as before, so a missing
    one still fails loudly instead of silently falling back to frequency order.
    """
    if mux_slots is None:
        return None
    if single_mux or all(label in mux_slots for label in unit):
        return {label: mux_slots[label] for label in unit}
    return None
