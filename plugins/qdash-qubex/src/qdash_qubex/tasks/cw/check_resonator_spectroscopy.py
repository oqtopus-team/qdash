from __future__ import annotations

import copy
import logging
import math
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any, ClassVar, cast

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    outputs,
    run_logger,
    set_figure_role,
)
from qdash_qubex import params
from qdash_qubex.analysis.spectroscopy import (
    NUM_RESONATORS,
    BareShiftBoundary,
    EstimateResonatorFrequencyConfig,
    annotate_resonator_assignments,
    create_bare_shift_boundary_estimator,
    create_marked_figure,
    estimate_local_bare_shift_boundary,
    estimate_minimum_usable_power,
    estimate_optimal_powers,
    estimate_resonator_frequency_from_figure,
    guess_sorted_slots_for_partial_mux,
    peak_positions_from_assignment_order,
    remove_known_false_spikes_from_figure,
)
from qdash_qubex.tasks._runtime.batch_runner import CallableBatchRunner
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    guard_quel3_execution,
    quel3_sweep_port_workaround,
    quel3_sweep_ports_workaround,
)
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw._resonator_sweep import (
    centered_multi_mux_resonator_spectroscopy,
    centered_resonator_spectroscopy,
    supports_centered_sweep,
    supports_multi_mux_sweep,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import plotly.graph_objs as go

    from qdash_qubex.analysis.spectroscopy import Resonance
    from qdash_qubex.backend import QubexBackend

logger = logging.getLogger(__name__)

# Temporary workaround: with shot_interval <= 0, qubex's Quel1BackendAdapter adds only a
# fixed 1-wave-block guard (64 samples / 128 ns). When a readout port's skew.yaml leading
# padding (wait + port_wait) exceeds 64 samples, qxdriver_quel1 rejects the sequence with
# "interval_words must be greater than or equal to waveform duration". 256 ns (2 blocks /
# 128 samples) covers wait + port_wait <= 128 samples at negligible cost (~1 s per MUX).
# Revert to 0.0 once qubex derives the zero-interval margin from the actual skew padding.
DEFAULT_RESONATOR_SPECTROSCOPY_INTERVAL = 256.0

_guess_sorted_slots_for_partial_mux = guess_sorted_slots_for_partial_mux

MUX_TARGETS_KEY = "qdash_mux_targets"
"""Key of a multi-MUX batch result that maps each MUX index to the label of its sweep.

A batch over the representatives of several MUXes keys each MUX's sweep by the
qubit label it ran for, so per-qid raw data extraction finds it, and adds this
index so ``postprocess`` finds the sweep of any qid of the MUX, including the
members a MUX-level result is distributed to.
"""


def _mux_index(qid: str) -> int:
    """MUX index of ``qid`` in the four-resonator layout the analysis assumes."""
    return int(qid) // NUM_RESONATORS


def _sweep_for_qid(raw_result: Any, qid: str) -> Any:
    """The sweep of ``qid``'s MUX: a multi-MUX batch result's entry, else the result itself.

    Raises:
        ValueError: If a multi-MUX result has no sweep for ``qid``'s MUX.
    """
    if not isinstance(raw_result, dict) or MUX_TARGETS_KEY not in raw_result:
        return raw_result
    label = raw_result[MUX_TARGETS_KEY].get(str(_mux_index(qid)))
    if label is None or label not in raw_result:
        msg = (
            f"The multi-MUX resonator sweep has no result for qid={qid} "
            f"(MUX {_mux_index(qid)}); swept MUXes: {sorted(raw_result[MUX_TARGETS_KEY])}"
        )
        raise ValueError(msg)
    return raw_result[label]


@dataclass(frozen=True)
class _Marking:
    """Detected resonances and powers drawn on the marked figure."""

    resonances: list[Resonance]
    local_boundaries: list[BareShiftBoundary]
    optimal_powers: list[float]


@dataclass(frozen=True)
class _Assignment:
    """MUX slot assignment annotated on the marked figure."""

    sorted_slots: Sequence[int | None]
    frequencies: Sequence[float]
    peak_positions: dict[int, int]
    assignment_mode: str


def _marked_figures(
    analysis_fig: go.Figure,
    marking: _Marking | None,
    assignment: _Assignment | None,
    qid: str,
) -> list[go.Figure]:
    """Draw the analysis on a copy of the figure; nothing when no resonance was located."""
    if marking is None:
        return []
    marked_fig = create_marked_figure(
        analysis_fig,
        marking.resonances,
        local_boundaries=marking.local_boundaries,
        optimal_powers=marking.optimal_powers,
    )
    if assignment is not None:
        annotate_resonator_assignments(
            marked_fig,
            mux_index=int(qid) // NUM_RESONATORS,
            sorted_slots=assignment.sorted_slots,
            frequencies=assignment.frequencies,
            peak_positions=assignment.peak_positions,
            assignment_mode=assignment.assignment_mode,
        )
    set_figure_role(marked_fig, "marked")
    return [marked_fig]


class CheckResonatorSpectroscopy(QubexTask):
    """Task to check the resonator spectroscopy.

    This is a MUX-level task that performs spectroscopy on all resonators
    with the dedicated 8192 ns Qubex spectroscopy pulse. The scheduler executes it once
    per MUX, and the result will be used by all qubits in that MUX.

    Note: task_type remains "qubit" for frontend compatibility, but
    is_mux_level=True indicates this task runs once per MUX.
    """

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "MUX-level 2D readout frequency and power sweep that locates each resonator of the "
            "MUX and the power at which it shifts to its bare (punched-out) frequency. It "
            "writes resonator_frequency (also published as readout_frequency) and a "
            "readout_amplitude derived from an optimal power set a margin below that power "
            "boundary. Each power row's signed phase difference is centered on its median "
            "before its absolute value is plotted, so a residual electrical-delay offset does "
            "not fold a resonance into an inverted dip or a double peak."
        ),
        when_to_use=(
            "Run it at the start of bring-up, after capture delay correction, to obtain the "
            "first readout frequency and amplitude. Check resonator_assignment_order when the "
            "MUX's resonator frequency order differs from the default."
        ),
        prerequisites=(
            "None from calibration storage; the frequency range defaults by readout band.",
        ),
        evaluation_guidance=(
            "The marked plot's overlays can hide a punch-out. When the result lists two "
            "figures (index 0 marked, index 1 raw), fetch both (qdash_build_qcal_evidence with "
            "maxFigures: 2, or qdash_get_task_figures with index 0 and 1) and call qcal_evaluate "
            "with its task_id and figure_indices: [1, 0], so the raw plot is read first, "
            "unobstructed, and the marker placement on the marked plot second. When it lists "
            "only one figure (the analysis failed before marking, so index 0 is the raw plot), "
            "evaluate that figure with figure_index: 0; do not ask for figure_indices: [1, 0]."
        ),
    )
    is_mux_level: ClassVar[bool] = True
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "frequency_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.arange",
            default=None,
            description=(
                "Frequency range as [start, stop, step] in GHz. Leave blank to use "
                "the connected readout box's qubex default: low band "
                "[5.75, 6.75, 0.002], high band [9.75, 10.75, 0.002]."
            ),
        ),
        "power_range": RunParameterSpec(
            unit=Unit.dB,
            value_type="np.arange",
            default=(-60, 5, 5),
            description=(
                "Power range as [start, stop, step] in dB. The qubex default is "
                "[-60, 5, 5] dB. The stop value is exclusive."
            ),
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=1024,
            description="Number of shots for resonator spectroscopy",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_RESONATOR_SPECTROSCOPY_INTERVAL,
            description=(
                "Time interval between shots. The 256 ns default leaves room for readout "
                "skew padding on QuEL-1; 0 can fail when that padding exceeds 64 samples."
            ),
        ),
        "resonator_assignment_order": RunParameterSpec(
            unit=Unit.none,
            value_type="list",
            default=[3, 0, 2, 1],
            description=(
                "Qubit offsets within each MUX in increasing resonator-frequency order. "
                "Enter a JSON array containing each offset from 0 to 3 exactly once. "
                "The default is [3, 0, 2, 1]. For 16Q, use [0, 3, 1, 2] when the "
                "frequency order is mux[0] < mux[3] < mux[1] < mux[2]."
            ),
        ),
    }
    _analysis_config: ClassVar[EstimateResonatorFrequencyConfig] = (
        EstimateResonatorFrequencyConfig()
    )
    _bare_shift_estimator_type: ClassVar[str] = "high_frequency_strength"
    _bare_shift_strength_limit: ClassVar[float] = 4.0
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.resonator_frequency.publish(
            "resonator_frequency", "readout_frequency"
        ).with_description("Estimated resonator frequency from spectroscopy"),
        params.optimal_power.with_description(
            "Estimated optimal readout power from the minimum usable power "
            "and local bare-shift boundary."
        ),
        params.readout_amplitude.with_description(
            "Readout amplitude converted from optimal_power (amplitude = 10**(optimal_power/20))."
        ),
    )

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        # A batch resolves every representative on this one instance. A blank
        # frequency_range resolves to each qid's own readout box default, so
        # MUXes on low- and high-band boxes each sweep their own band.
        self._auto_resolved_frequency_range = False
        self._resolved_frequency_ranges: dict[str, Any] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task.

        Returns two figures:
        1. Raw figure (original spectroscopy data)
        2. Marked figure (with detected resonances annotated)

        This method can be called for any qid in the MUX, and it will extract
        the appropriate resonator frequency based on the qid's position in the MUX.
        A multi-MUX batch result is first narrowed to the sweep of the qid's MUX.
        """
        result = _sweep_for_qid(run_result.raw_result, qid)
        raw_fig = cast("go.Figure", result["fig"])
        analysis_fig = self._prepare_analysis_figure(raw_fig)

        # Estimate resonator frequency and create marked figure
        estimated_frequency = 0.0
        optimal_power: float | None = None
        readout_amplitude: float | None = None
        minimum_usable_power: float | None = None
        local_boundaries: list[BareShiftBoundary] | None = None
        optimal_powers: list[float] | None = None
        marking: _Marking | None = None
        assignment: _Assignment | None = None
        analysis_error: str | None = None
        assignment_error: str | None = None
        try:
            config = self._analysis_config
            boundary = BareShiftBoundary(
                low_power=config.low_power,
                high_power_min=config.high_power_min,
                high_power_max=config.high_power_max,
            )

            estimator_type = self._bare_shift_estimator_type
            if estimator_type and estimator_type != "config":
                trace = analysis_fig.data[0]
                estimator = create_bare_shift_boundary_estimator(
                    type=estimator_type,
                    args={"strength_limit": self._bare_shift_strength_limit},
                )
                boundary = estimator.estimate_bare_shift_boundary(
                    list(trace.x), list(trace.y), list(trace.z)
                )
                config = config.with_boundary(boundary)
                run_logger(logger).info(
                    f"[BareShift] qid={qid} estimator={estimator_type} "
                    f"low={boundary.low_power} high=[{boundary.high_power_min}, "
                    f"{boundary.high_power_max}]"
                )

            resonances, rejected, frequencies = estimate_resonator_frequency_from_figure(
                analysis_fig, config
            )
            trace = analysis_fig.data[0]
            ys = list(trace.y)
            zs = list(trace.z)
            minimum_usable_power = estimate_minimum_usable_power(
                ys,
                zs,
                boundary.low_power,
                correlation_coefficient_min=(
                    config.minimum_usable_power_correlation_coefficient_min
                ),
            )
            local_boundaries = [
                estimate_local_bare_shift_boundary(ys, resonance)
                for resonance in resonances + rejected
            ]
            selected_local_boundaries = local_boundaries[: len(resonances)]
            optimal_powers = estimate_optimal_powers(
                ys,
                selected_local_boundaries,
                minimum_usable_power,
                fallback_low_power=boundary.low_power,
            )
            marking = _Marking(resonances, selected_local_boundaries, optimal_powers)

            id_in_mux = int(qid) % 4
            assignment_order = self._resonator_assignment_order()
            peak_positions = peak_positions_from_assignment_order(assignment_order)
            sorted_slots, assignment_mode = guess_sorted_slots_for_partial_mux(
                list(trace.x),
                frequencies,
            )
            assignment = _Assignment(sorted_slots, frequencies, peak_positions, assignment_mode)
            assigned_slot = peak_positions[id_in_mux]
            resonance_index = (
                sorted_slots.index(assigned_slot) if assigned_slot in sorted_slots else None
            )
            if resonance_index is not None and resonance_index < len(optimal_powers):
                estimated_frequency = frequencies[resonance_index]
                optimal_power = optimal_powers[resonance_index]
                readout_amplitude = float(10 ** (optimal_power / 20))
                # The run logger forwards these to the Prefect UI
                run_logger(logger).info(
                    f"Estimated resonator frequency for qid={qid}: "
                    f"{estimated_frequency:.6f} GHz (id_in_mux={id_in_mux}, "
                    f"assigned_slot={assigned_slot}, "
                    f"assignment_mode={assignment_mode}, "
                    f"optimal_power={optimal_power:.2f} dB, "
                    f"readout_amplitude={readout_amplitude:.6f} a.u., "
                    f"all={[f'{f:.6f}' for f in frequencies]})"
                )
            else:
                assignment_error = (
                    f"Resonator assignment failed for qid={qid}: "
                    f"assignment_order={list(assignment_order)}, "
                    f"assigned_slot={assigned_slot}, detected_slots={sorted_slots}, "
                    f"mode={assignment_mode}, "
                    f"detected_frequencies={[float(frequency) for frequency in frequencies]}"
                )
                run_logger(logger).warning(assignment_error)
        except Exception as exc:
            analysis_error = f"Resonator analysis failed for qid={qid}: {type(exc).__name__}: {exc}"
            run_logger(logger).error(analysis_error)
            logger.warning(
                "Failed to estimate resonator frequency for qid=%s",
                qid,
                exc_info=True,
            )

        # Return the marked figure first (annotated resonances are the most
        # useful for review), then the raw figure. Marking is built apart from
        # the analysis so a plotting error keeps the estimated outputs.
        set_figure_role(raw_fig, "raw")
        figures, warnings = build_figures(
            lambda: _marked_figures(analysis_fig, marking, assignment, qid),
            task_name=self.name,
            qid=qid,
        )
        figures.append(raw_fig)

        # Create a deep copy of output_parameters to avoid sharing state
        # between multiple qids (output_parameters is a ClassVar)
        output_params_copy = copy.deepcopy(self.output_parameters)
        output_params_copy["resonator_frequency"].value = estimated_frequency
        if optimal_power is not None:
            output_params_copy["optimal_power"].value = optimal_power
        if readout_amplitude is not None:
            output_params_copy["readout_amplitude"].value = readout_amplitude
        for value in output_params_copy.values():
            value.execution_id = execution_id

        error_msg: str | None = None
        if analysis_error is not None:
            error_msg = analysis_error
        elif assignment_error is not None:
            error_msg = assignment_error
        elif not math.isfinite(estimated_frequency) or estimated_frequency <= 0.0:
            error_msg = f"Invalid resonator frequency for qid={qid}: {estimated_frequency:.6f} GHz"
        elif optimal_power is None or not math.isfinite(optimal_power):
            error_msg = f"Invalid optimal_power for qid={qid}: {optimal_power}"
        elif (
            readout_amplitude is None
            or not math.isfinite(readout_amplitude)
            or readout_amplitude <= 0.0
        ):
            error_msg = f"Invalid readout_amplitude for qid={qid}: {readout_amplitude}"

        if error_msg is not None:
            run_logger(logger).error(error_msg)
            return PostProcessResult(
                output_parameters={},
                figures=figures,
                validation_error=error_msg,
                warnings=warnings,
            )

        return PostProcessResult(
            output_parameters=output_params_copy,
            figures=figures,
            warnings=warnings,
        )

    def _prepare_analysis_figure(self, raw_fig: go.Figure) -> go.Figure:
        """Apply script-compatible denoising to a copy of the raw figure."""
        return remove_known_false_spikes_from_figure(raw_fig)

    def _frequency_range(self, qid: str | None = None) -> Any:
        """The sweep of ``qid``: an explicit override, its resolved box default, or ``None``.

        ``None`` lets Qubex select by the target's readout box type.
        """
        if self._auto_resolved_frequency_range:
            return None if qid is None else self._resolved_frequency_ranges.get(qid)
        parameter = self.run_parameters["frequency_range"]
        return None if parameter.value is None else parameter.get_value()

    def _resonator_assignment_order(self) -> list[int]:
        """Return a validated frequency-sorted permutation of MUX offsets."""
        value = self.run_parameters["resonator_assignment_order"].get_value()
        peak_positions_from_assignment_order(value)
        return [int(offset) for offset in value]

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Populate ``qid``'s effective device-specific sweep before it is recorded.

        A blank ``frequency_range`` becomes ``qid``'s readout box default, kept
        per qid so a later qid of the batch resolves its own box's band instead
        of reusing the previous one.
        """
        super().resolve_run_parameters(backend, qid)
        parameter = self.run_parameters["frequency_range"]
        if parameter.value is not None and not self._auto_resolved_frequency_range:
            return

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        box = exp.ctx.experiment_system.get_readout_box_for_qubit(label)
        parameter.value = tuple(box.traits.default_readout_frequency_range)
        self._auto_resolved_frequency_range = True
        self._resolved_frequency_ranges[qid] = parameter.get_value()

    def _measure(self, exp: Any, label: str, resonator_label: str, frequency_range: Any) -> Any:
        """Sweep ``label``'s MUX over ``frequency_range`` and readout power.

        A Qubex ``Experiment`` runs the median-centered sweep in
        ``_resonator_sweep``; an experiment without its primitives falls back to
        Qubex ``resonator_spectroscopy``.
        """
        power_range = self.run_parameters["power_range"].get_value()
        n_shots = self.run_parameters["shots"].get_value()
        shot_interval = self.run_parameters["interval"].get_value()
        with (
            guard_quel3_execution(f"resonator spectroscopy of {label}"),
            quel3_sweep_port_workaround(exp, resonator_label),
        ):
            if supports_centered_sweep(exp):
                return centered_resonator_spectroscopy(
                    exp,
                    label,
                    frequency_range=frequency_range,
                    power_range=power_range,
                    n_shots=n_shots,
                    shot_interval=shot_interval,
                )
            return exp.resonator_spectroscopy(
                target=label,
                frequency_range=frequency_range,
                power_range=power_range,
                n_shots=n_shots,
                shot_interval=shot_interval,
            )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        self._resonator_assignment_order()
        exp = self.get_experiment(backend)
        result = self._measure(
            exp,
            self.get_qubit_label(backend, qid),
            self.get_resonator_label(backend, qid),
            self._frequency_range(qid),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)

    def _measure_muxes(
        self, exp: Any, ranges: dict[str, Any], resonator_labels: Mapping[str, str]
    ) -> dict[str, Any]:
        """Sweep the MUXes of ``ranges``' labels (one per MUX) over their own ranges.

        A Qubex ``Experiment`` sweeps them together with
        ``centered_multi_mux_resonator_spectroscopy``, isolating every swept
        readout port on QuEL-3. An experiment without its primitives sweeps each
        MUX in turn with :meth:`_measure`.
        """
        labels = list(ranges)
        if len(labels) < 2 or not supports_multi_mux_sweep(exp):
            return {
                label: self._measure(exp, label, resonator_labels[label], ranges[label])
                for label in labels
            }
        with (
            guard_quel3_execution(f"resonator spectroscopy of {', '.join(labels)}"),
            quel3_sweep_ports_workaround(exp, [resonator_labels[label] for label in labels]),
        ):
            return centered_multi_mux_resonator_spectroscopy(
                exp,
                labels,
                frequency_range=ranges,
                power_range=self.run_parameters["power_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
            )

    @cached_property
    @override
    def batch_runner(self) -> CallableBatchRunner:
        """Sweeps each MUX of a batch once (see :meth:`_run_batch`)."""
        return CallableBatchRunner(self._run_batch)

    def _run_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits.

        Qids of one MUX share one sweep of that MUX, as :meth:`run` measures it.
        Qids of several MUXes, such as the MUX representatives of a
        ``parallel_batch`` chunk, sweep each MUX once, together when the
        experiment supports it; the result keys each sweep by the qubit label of
        the first qid of its MUX, with ``MUX_TARGETS_KEY`` mapping MUX indices to
        those labels.
        """
        self._resonator_assignment_order()
        exp = self.get_experiment(backend)
        qid_by_mux: dict[int, str] = {}
        for qid in qids:
            qid_by_mux.setdefault(_mux_index(qid), qid)
        if len(qid_by_mux) < 2:
            result: Any = self._measure(
                exp,
                self.get_qubit_label(backend, qids[0]),
                self.get_resonator_label(backend, qids[0]),
                self._frequency_range(qids[0]),
            )
        else:
            label_by_mux = {
                mux: self.get_qubit_label(backend, qid) for mux, qid in qid_by_mux.items()
            }
            sweeps = self._measure_muxes(
                exp,
                {label_by_mux[mux]: self._frequency_range(qid) for mux, qid in qid_by_mux.items()},
                {
                    label_by_mux[mux]: self.get_resonator_label(backend, qid)
                    for mux, qid in qid_by_mux.items()
                },
            )
            result = {
                **{label: sweeps[label] for label in label_by_mux.values()},
                MUX_TARGETS_KEY: {str(mux): label for mux, label in label_by_mux.items()},
            }
        self.save_calibration(backend)
        return RunResult(raw_result=result)
