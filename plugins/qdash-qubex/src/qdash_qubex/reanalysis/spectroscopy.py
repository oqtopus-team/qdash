"""Re-run the resonator and qubit spectroscopy analyses on a raw figure.

Each analyzer mirrors its task's ``postprocess``: it returns the marked figure and the seed
outputs the task would publish, for QDash's preview-only reanalysis endpoints.
"""

from __future__ import annotations

import math

from qdash.plugin_sdk import (
    ReanalysisOutput,
    ReanalysisParameterError,
    ReanalysisRequest,
    ReanalysisResult,
    Unit,
    convert_unit,
)
from qdash_qubex.analysis.spectroscopy import (
    compute_coarse_control_amplitude,
    create_bare_shift_boundary_estimator,
    create_marked_figure,
    estimate_and_mark_qubit_figure,
    estimate_resonator_frequency_from_figure,
    mark_coarse_control_amplitude,
    remove_known_false_spikes_from_figure,
)
from qdash_qubex.reanalysis import grid, resonator_assignment, stored_params

DEFAULT_BARE_SHIFT_ESTIMATOR = "high_frequency_strength"
DEFAULT_BARE_SHIFT_STRENGTH_LIMIT = 4.0


def analyze_resonator_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckResonatorSpectroscopy``'s analysis on its raw figure.

    Known instrument spikes are removed, the bare-shift boundary is estimated, and the
    optimal readout power and amplitude are derived for the requested qubit.

    Raises:
        ReanalysisParameterError: The overrides and stored run parameters give an invalid
            analysis configuration.
        ReanalysisInputError: The frequency window leaves too few points.
        ReanalysisQubitError: The qubit ID is not an integer.
    """
    try:
        config = stored_params.build_resonator_config(request)
    except ValueError as exc:
        raise ReanalysisParameterError(str(exc)) from exc

    denoised_fig = remove_known_false_spikes_from_figure(request.figure)
    # Partial-MUX slot guessing compares the resonances with the measured sweep's
    # bounds, so it keeps the whole sweep's frequencies when a window is cut.
    scan_xs = list(denoised_fig.data[0].x)
    # The spike ranges depend on the whole sweep's band, so the window is cut afterwards.
    analysis_fig = grid.apply_frequency_window(
        denoised_fig,
        request.overrides.get("frequency_min"),
        request.overrides.get("frequency_max"),
    )
    window_trims_sweep = len(analysis_fig.data[0].x) < len(scan_xs)

    # Older results stored analysis settings as run parameters. Newer results use
    # the task's internal analysis default when no explicit reanalysis override exists.
    estimator_type = request.setting("bare_shift_estimator_type", DEFAULT_BARE_SHIFT_ESTIMATOR)
    if estimator_type and estimator_type != "config":
        strength_limit = request.setting(
            "bare_shift_strength_limit", DEFAULT_BARE_SHIFT_STRENGTH_LIMIT
        )
        if strength_limit is None:
            strength_limit = DEFAULT_BARE_SHIFT_STRENGTH_LIMIT
        estimator = create_bare_shift_boundary_estimator(
            type=estimator_type, args={"strength_limit": float(strength_limit)}
        )
        trace = analysis_fig.data[0]
        boundary = estimator.estimate_bare_shift_boundary(
            list(trace.x), list(trace.y), list(trace.z)
        )
        config = config.with_boundary(boundary)

    resonances, rejected, frequencies = estimate_resonator_frequency_from_figure(
        analysis_fig, config
    )

    trace = analysis_fig.data[0]
    local_boundaries, optimal_powers = resonator_assignment.estimate_resonator_powers(
        request.qid, list(trace.y), list(trace.z), config, resonances, rejected
    )
    # Boundaries cover the selected resonances followed by the rejected ones;
    # optimal powers cover the selected ones, which come first.
    marked_fig = create_marked_figure(
        analysis_fig,
        resonances,
        rejected_resonances=rejected,
        local_boundaries=local_boundaries,
        optimal_powers=optimal_powers,
    )

    resonance_index = resonator_assignment.resonance_index_for_qid(
        request.qid,
        scan_xs,
        frequencies,
        assignment_order=resonator_assignment.pick_resonator_assignment_order(request),
        marked_fig=marked_fig,
        guess_partial_mux=not window_trims_sweep,
    )
    readout_frequency = float(frequencies[resonance_index]) if resonance_index is not None else 0.0
    outputs = [ReanalysisOutput(name="readout_frequency", value=readout_frequency, unit="GHz")]
    if (
        resonance_index is not None
        and optimal_powers is not None
        and resonance_index < len(optimal_powers)
    ):
        optimal_power = float(optimal_powers[resonance_index])
        outputs.append(ReanalysisOutput(name="optimal_power", value=optimal_power, unit="dB"))
        outputs.append(
            ReanalysisOutput(
                name="readout_amplitude", value=float(10 ** (optimal_power / 20)), unit="a.u."
            )
        )
    return ReanalysisResult(figure=marked_fig, outputs=tuple(outputs))


def analyze_qubit_spectroscopy(request: ReanalysisRequest) -> ReanalysisResult:
    """Re-run ``CheckQubitSpectroscopy``'s analysis on its raw figure.

    Besides the f01 estimate it returns the ``coarse_qubit_frequency`` and
    ``coarse_control_amplitude`` seeds and draws the coarse amplitude on the marked figure.
    ``qubit_frequency`` is kept as an alias of the coarse f01 for existing callers.

    Raises:
        ReanalysisParameterError: The overrides and stored run parameters give an invalid
            analysis configuration.
        ReanalysisInputError: The frequency window or ``top_power`` leaves too few points.
    """
    try:
        config = stored_params.build_qubit_config(request)
    except ValueError as exc:
        raise ReanalysisParameterError(str(exc)) from exc

    analysis_fig = grid.apply_frequency_window(
        request.figure,
        request.overrides.get("frequency_min"),
        request.overrides.get("frequency_max"),
    )
    analysis_fig = grid.drop_rows_from_top_power(analysis_fig, config.top_power)
    marked_fig, freq_result = estimate_and_mark_qubit_figure(
        analysis_fig, config, retry_with_trim=bool(request.overrides.get("retry_with_trim"))
    )

    outputs: list[ReanalysisOutput] = []
    if freq_result.f01 is not None:
        f01_frequency = float(freq_result.f01.frequency)
        repr_db = float(freq_result.f01.repr_db)
        coarse_control_amplitude, marker_db = compute_coarse_control_amplitude(repr_db)
        mark_coarse_control_amplitude(marked_fig, coarse_control_amplitude, marker_db)
        outputs.extend(
            [
                ReanalysisOutput(name="qubit_frequency", value=f01_frequency, unit="GHz"),
                ReanalysisOutput(name="coarse_qubit_frequency", value=f01_frequency, unit="GHz"),
                ReanalysisOutput(
                    name="coarse_control_amplitude",
                    value=float(coarse_control_amplitude),
                    unit="a.u.",
                ),
                ReanalysisOutput(name="f01_repr_db", value=repr_db, unit="dB"),
                ReanalysisOutput(
                    name="f01_quality_level",
                    value=float(freq_result.f01.quality_level),
                    unit="a.u.",
                ),
            ]
        )
    alpha_ghz = freq_result.anharmonicity
    if alpha_ghz is not None and math.isfinite(alpha_ghz):
        alpha_mhz = convert_unit(float(alpha_ghz), Unit.GHz, Unit.MHz)
        outputs.append(ReanalysisOutput(name="qubit_anharmonicity", value=alpha_mhz, unit="MHz"))
    return ReanalysisResult(figure=marked_fig, outputs=tuple(outputs))
