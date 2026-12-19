import asyncio
import concurrent.futures
import copy
import logging
import math
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
from qubex.experiment.experiment_constants import DEFAULT_SHOTS
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterModel,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    TaskWarning,
    Unit,
    inputs,
    outputs,
    run_logger,
    set_figure_role,
)
from qdash.plugin_sdk.quality_warnings import frequency_edge_warning
from qdash_qubex.analysis.spectroscopy import (
    EstimateQubitFrequencyConfig,
    compute_coarse_control_amplitude,
    mark_coarse_control_amplitude,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.cw import multiplexed_multi_qubit_spectroscopy
from qdash_qubex.tasks._multiplexed.sweep import default_max_readout_span_ghz
from qdash_qubex.tasks._runtime.batch_inputs import (
    mux_units,
    required,
    resolve_batch_inputs,
)
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.quel3_workarounds import (
    aborts_hardware_use,
    guard_quel3_execution,
    linked_errors,
    quel3_sweep_port_workaround,
    quel3_sweep_ports_workaround,
)
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw._qubit_spectroscopy.analysis import (
    LOW_QUALITY_LEVEL,
    F01Estimate,
    estimate_f01,
)
from qdash_qubex.tasks.cw._qubit_spectroscopy.recovery import MIN_F01_GHZ, recover_f01
from qdash_qubex.tasks.cw._qubit_spectroscopy.sweep import (
    SpectroscopyInputs,
    auto_frequency_range,
    sweep_bounds,
)

if TYPE_CHECKING:
    import plotly.graph_objs as go

logger = logging.getLogger(__name__)

DEFAULT_QUBIT_SPECTROSCOPY_INTERVAL = 1024.0


class CheckQubitSpectroscopy(QubexTask):
    """Task to check the qubit frequencies.

    This task performs qubit spectroscopy with the dedicated 1024 ns Qubex
    readout pulse and estimates the qubit frequency (f01) and optionally the f12
    transition frequency from the spectroscopy data. The f12 estimate remains
    diagnostic and is not published as calibrated anharmonicity.
    """

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "2D drive frequency and power spectroscopy read out dispersively. It estimates f01 "
            "on a 5 MHz grid, published as coarse_qubit_frequency and control_frequency, and a "
            "coarse_control_amplitude seed from the power at which the f01 line appears. An f12"
            " estimate is reported only in logs and figures. A qubit with no f01 is measured "
            "again, once with the readout amplitude raised by retry_readout_power_offset_db, "
            "then, when its sweep was narrowed to a qubit frequency window, once over the full "
            "control-box band. With multiplex_qubits (Beta), the qubits of one MUX are measured "
            "together, a readout-band pair at a time."
        ),
        when_to_use=(
            "Run it after resonator spectroscopy when the qubit frequency is unknown. Its "
            "outputs are seeds: CheckControlAmplitude and CheckAdaptiveChevron refine them."
        ),
        prerequisites=(
            "readout_frequency (or resonator_frequency) and readout_amplitude are stored.",
        ),
        evaluation_guidance=(
            "The marked plot's overlays can hide the f01 line. When the result lists two "
            "figures (index 0 marked, index 1 raw), fetch both (qdash_build_qcal_evidence with "
            "maxFigures: 2, or qdash_get_task_figures with index 0 and 1) and call qcal_evaluate "
            "with its task_id and figure_indices: [1, 0], so the raw plot is read first, "
            "unobstructed, and the marker placement on the marked plot second. When it lists "
            "only one figure (the analysis failed before marking, so index 0 is the raw plot), "
            "evaluate that figure with figure_index: 0; do not ask for figure_indices: [1, 0]. "
            "Judge the marker alignment on the f01 transition, not on f12 or a spur."
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude,
        params.qubit_frequency_window_min.optional(),
        params.qubit_frequency_window_max.optional(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "simultaneous_drive": RunParameterSpec(
            unit=Unit.au,
            value_type="bool",
            default=True,
            description=(
                "Whether control and readout pulses start together. "
                "False starts readout after the control pulse ends."
            ),
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots for qubit spectroscopy",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_QUBIT_SPECTROSCOPY_INTERVAL,
            description="Time interval between shots",
        ),
        "frequency_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.arange",
            default=None,
            description=(
                "Frequency range as [start, stop, step] in GHz. Leave blank to use "
                "the connected control box's qubex default: low band "
                "[3.0, 5.75, 0.005], high band [6.5, 9.75, 0.005]."
            ),
        ),
        "power_range": RunParameterSpec(
            unit=Unit.dB,
            value_type="np.arange",
            default=(-60, 0, 5),
            description=(
                "Power range as [start, stop, step] in dB. The QDash default is "
                "[-60, 0, 5] dB. The stop value is exclusive."
            ),
        ),
        "retry_readout_power_offset_db": RunParameterSpec(
            unit=Unit.dB,
            value_type="float",
            default=5.0,
            description=(
                "Readout amplitude uplift in dB for one re-measurement of a qubit whose sweep "
                "finds no f01, capped at amplitude 1.0. Set 0 to skip it."
            ),
        ),
        "retry_full_band_on_window_miss": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=True,
            description=(
                "Re-measure a qubit once over the full control-box band when its sweep was "
                "narrowed to a qubit frequency window and still finds no f01. An explicit "
                "frequency_range is never widened."
            ),
        ),
        "multiplex_qubits": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "Beta. Measure the qubits of one MUX together, a readout-band pair at a time "
                "(diagonal MUX slots first), through a temporary QDash-side shim. Steps then "
                "run this call as one batch per MUX. Pairs whose drive sweeps share a control "
                "port are measured one qubit at a time. False measures one qubit at a time."
            ),
        ),
        "max_readout_span_ghz": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "Largest readout frequency span in GHz of qubits measured together when "
                "multiplex_qubits is true; a wider pair is measured one qubit at a time. Leave "
                "blank to use the backend default, recorded before the run: 0.375 GHz fits "
                "QuEL-1's +/-200 MHz AWG range around a centered carrier, and 0.95 GHz fits "
                "QuEL-3's 1.0 GHz readout bandwidth with a 50 MHz margin."
            ),
        ),
        "allow_adjacent_multiplex": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "When multiplex_qubits is true, also pair qubits in adjacent MUX slots when the "
                "diagonal pairs exceed max_readout_span_ghz and adjacent pairs need fewer "
                "measurements."
            ),
        ),
    }
    _analysis_config: ClassVar[EstimateQubitFrequencyConfig] = EstimateQubitFrequencyConfig()
    _retry_with_trim: ClassVar[bool] = True
    _seed_amplitude_headroom_db: ClassVar[float] = 10.0
    _max_coarse_control_amplitude: ClassVar[float] = 1.0

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._auto_resolved_frequency_range: bool = False
        self._resolved_frequency_ranges: dict[str, tuple[float, float, float]] = {}
        # Per-qid inputs and input errors of a multiplexed batch, which resolves
        # each qubit's inputs itself instead of sharing input_parameters.
        self._batch_qubit_inputs: dict[str, SpectroscopyInputs] = {}
        self._batch_input_errors: dict[str, str] = {}
        # f01 estimates made during recovery, reused by postprocess for the same figure.
        self._f01_estimates: dict[str, tuple[Any, F01Estimate]] = {}
        # Qubits whose accepted sweep is the full band a recovery retry measured.
        self._full_band_qids: set[str] = set()
        # Per-qid measurement or recovery failures, each failing only its own qubit.
        self._qubit_errors: dict[str, str] = {}

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.coarse_qubit_frequency.publish(
            "coarse_qubit_frequency", "control_frequency"
        ).with_description(
            "Coarse f01 estimate from spectroscopy (5 MHz grid). NOT a calibrated "
            "qubit_frequency (those come from a Rabi-detuning fit such as "
            "CheckAdaptiveChevron); this is intended as a seed for downstream "
            "frequency-refinement tasks."
        ),
        params.f01_repr_db,
        params.f01_quality_level,
        params.coarse_control_amplitude.with_description(
            "Coarse drive-amplitude threshold derived from f01_repr_db "
            "with an additional headroom uplift. NOT a calibrated "
            "control_amplitude (those come from a Rabi-rate-based fit such as "
            "CheckControlAmplitude); this is a spectroscopy-derived seed for "
            "downstream chevron/amplitude calibration."
        ),
    )

    def _compute_coarse_control_amplitude(self, repr_db: float) -> tuple[float, float]:
        return compute_coarse_control_amplitude(
            repr_db,
            headroom_db=self._seed_amplitude_headroom_db,
            max_amplitude=self._max_coarse_control_amplitude,
        )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task.

        Returns two figures:
        1. Raw figure (original spectroscopy data)
        2. Marked figure (with detected frequencies annotated)
        """
        input_error = self._batch_input_errors.get(qid)
        if input_error is not None:
            return PostProcessResult(output_parameters={}, figures=[], validation_error=input_error)
        label = self.get_qubit_label(backend, qid)
        raw_fig = _spectroscopy_figure(run_result.raw_result.get(label))
        qubit_error = self._qubit_errors.get(qid)
        if qubit_error is not None:
            # A failed retry publishes nothing but keeps the first sweep for diagnosis.
            figures: list[go.Figure] = []
            if raw_fig is not None:
                set_figure_role(raw_fig, "raw")
                figures.append(raw_fig)
            return PostProcessResult(
                output_parameters={}, figures=figures, validation_error=qubit_error
            )
        if raw_fig is None:
            error_msg = f"CheckQubitSpectroscopy for {label}: no spectroscopy figure in the result"
            run_logger(logger).error(error_msg)
            return PostProcessResult(output_parameters={}, figures=[], validation_error=error_msg)

        estimate = self._estimate_f01(raw_fig, qid)
        marked_fig = estimate.marked_fig
        estimated_frequency = estimate.frequency
        estimated_repr_db = estimate.repr_db
        estimated_quality_level = estimate.quality_level

        figure_warnings = list(estimate.figure_warnings)
        coarse_marker: tuple[float, float] | None = None

        # Create a deep copy of output_parameters to avoid sharing state
        output_params_copy = copy.deepcopy(self.output_parameters)
        output_params_copy["coarse_qubit_frequency"].value = estimated_frequency
        if estimated_repr_db is not None:
            output_params_copy["f01_repr_db"].value = estimated_repr_db
            coarse_control_amplitude, coarse_control_marker_db = (
                self._compute_coarse_control_amplitude(estimated_repr_db)
            )
            output_params_copy["coarse_control_amplitude"].value = coarse_control_amplitude
            coarse_marker = (coarse_control_amplitude, coarse_control_marker_db)
            run_logger(logger).info(
                f"Coarse control amplitude for qid={qid}: "
                f"{coarse_control_amplitude:.6f} a.u. "
                f"(from f01_repr_db={estimated_repr_db:.2f} dB, "
                f"marker={coarse_control_marker_db:.2f} dB)"
            )
        if estimated_quality_level is not None:
            output_params_copy["f01_quality_level"].value = estimated_quality_level
        for value in output_params_copy.values():
            value.execution_id = execution_id

        # Return the marked figure first (annotated frequencies are the most
        # useful for review), then the raw figure.
        def marked_figures() -> "list[go.Figure]":
            if marked_fig is None:
                return []
            if coarse_marker is not None:
                mark_coarse_control_amplitude(marked_fig, *coarse_marker)
            set_figure_role(marked_fig, "marked")
            return [marked_fig]

        figures, warnings = build_figures(marked_figures, task_name=self.name, qid=qid)
        figure_warnings.extend(warnings)
        set_figure_role(raw_fig, "raw")
        figures.append(raw_fig)

        # Validate qubit frequency range.
        # We still return figures so they are saved before the task is marked failed.
        # Invalid outputs are excluded so they are not persisted to the DB.
        if estimated_frequency < MIN_F01_GHZ:
            error_msg = (
                f"Qubit frequency too low for qid={qid}: "
                f"{estimated_frequency:.6f} GHz < {MIN_F01_GHZ} GHz"
            )
            run_logger(logger).error(error_msg)
            return PostProcessResult(
                output_parameters={},
                figures=figures,
                validation_error=error_msg,
                warnings=figure_warnings,
            )

        return PostProcessResult(
            output_parameters=output_params_copy,
            figures=figures,
            warnings=[
                *self._quality_warnings(qid, estimated_frequency, estimated_quality_level),
                *figure_warnings,
            ],
        )

    def _estimate_f01(self, raw_fig: "go.Figure", qid: str) -> F01Estimate:
        """The f01 estimate of ``raw_fig``: the one recovery already made, else a new one."""
        cached = self._f01_estimates.pop(qid, None)
        if cached is not None and cached[0] is raw_fig:
            return cached[1]
        return estimate_f01(
            raw_fig, self._analysis_config, retry_with_trim=self._retry_with_trim, qid=qid
        )

    def _quality_warnings(
        self, qid: str, frequency: float, quality_level: int | None
    ) -> list[TaskWarning]:
        """Borderline signals on an accepted f01: a weak peak, or one at the window's edge."""
        warnings: list[TaskWarning] = []
        if quality_level is not None and quality_level <= LOW_QUALITY_LEVEL:
            warnings.append(
                TaskWarning(
                    code="low_quality_level",
                    message=f"f01_quality_level={quality_level} (<= {LOW_QUALITY_LEVEL})",
                )
            )
        window = self._search_window(qid)
        if window is not None:
            edge = frequency_edge_warning(frequency, *window, range_name="window")
            if edge is not None:
                warnings.append(edge)
        return warnings

    def _search_window(self, qid: str) -> tuple[float, float] | None:
        """The frequency bounds f01 was searched in, as the sweep actually ran.

        An explicit sweep (``frequency_range``, or a recorded one re-executed) is what ran,
        so its bounds win over the window inputs. A sweep QDash resolved from the window is
        that window snapped to the control box grid, so the window inputs are its bounds.
        A full-band recovery sweep replaced that window, so its own bounds win.
        """
        resolved = self._resolved_frequency_ranges.get(qid)
        if resolved is not None and qid in self._full_band_qids:
            return sweep_bounds(lambda: np.arange(*resolved))
        if resolved is None:
            explicit = sweep_bounds(self._frequency_range)
            if explicit is not None:
                return explicit
        low, high = self._window_inputs(qid)
        if low is not None and high is not None and high > low:
            return low, high
        # A sweep resolved from the control box alone; None when Qubex chose it.
        return sweep_bounds(lambda: self._frequency_range_for(qid))

    def _window_inputs(self, qid: str) -> tuple[float | None, float | None]:
        """The qubit frequency window inputs of ``qid``: its own in a multiplexed batch."""
        inputs = self._batch_qubit_inputs.get(qid)
        if inputs is not None:
            return inputs.window_min, inputs.window_max
        return (
            self._optional_input_float("qubit_frequency_window_min"),
            self._optional_input_float("qubit_frequency_window_max"),
        )

    def _run_value(self, name: str) -> Any:
        """A run parameter's value, or its declared default when the snapshot lacks it."""
        parameter = self.run_parameters.get(name)
        if parameter is None:
            parameter = self.run_spec[name].create_model()
        return None if parameter.value is None else parameter.get_value()

    def _retry_option(self, name: str) -> Any:
        """A recovery retry option, or None (disabled) when a replayed snapshot lacks it.

        A fresh run carries every declared run parameter, so a missing key means the
        run parameters were replaced by a snapshot recorded before the retry options
        existed; that execution ran a single sweep, and its replay does too.
        """
        parameter = self.run_parameters.get(name)
        if parameter is None or parameter.value is None:
            return None
        return parameter.get_value()

    def _max_readout_span(self, exp: Any) -> float:
        """The explicit readout span override, or the backend default when it is blank."""
        span = self._run_value("max_readout_span_ghz")
        return default_max_readout_span_ghz(exp) if span is None else float(span)

    def _resolve_max_readout_span(self, backend: QubexBackend) -> None:
        """Record the backend's default readout span when multiplexing leaves it blank."""
        parameter = self.run_parameters.get("max_readout_span_ghz")
        if parameter is None or parameter.value is not None:
            return
        if self._run_value("multiplex_qubits"):
            parameter.value = default_max_readout_span_ghz(self.get_experiment(backend))

    def _frequency_range(self) -> Any:
        """Return an explicit override, or let qubex select by control box type."""
        parameter = self.run_parameters["frequency_range"]
        return None if parameter.value is None else parameter.get_value()

    def _frequency_range_for(self, qid: str) -> Any:
        """Return the per-qid auto-resolved sweep when present, else the shared range."""
        resolved = self._resolved_frequency_ranges.get(qid)
        if resolved is not None:
            return np.arange(*resolved)
        return self._frequency_range()

    def _optional_input_float(self, name: str) -> float | None:
        parameter = self.input_parameters.get(name)
        if parameter is None or parameter.value is None:
            return None
        try:
            value = float(parameter.value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        """Resolve ``qid``'s stored inputs before its sweep is recorded.

        ``resolve_run_parameters`` then narrows ``qid``'s recorded
        ``frequency_range`` to its own window, the sweep ``batch_run`` measures,
        with or without ``multiplex_qubits``.
        """
        self._resolve_qubit_inputs(backend, qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Populate the effective device-specific sweep before it is recorded."""
        super().resolve_run_parameters(backend, qid)
        self._full_band_qids.discard(qid)
        self._resolve_max_readout_span(backend)
        parameter = self.run_parameters["frequency_range"]
        if parameter.value is not None and not self._auto_resolved_frequency_range:
            return

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resolved_range = auto_frequency_range(exp, label, *self._window_inputs(qid))

        self._auto_resolved_frequency_range = True
        self._resolved_frequency_ranges[qid] = resolved_range
        parameter.value = resolved_range

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        readout_freq_param = self.input_parameters["readout_frequency"]
        if readout_freq_param is None or readout_freq_param.value is None:
            raise ValueError("readout_frequency input parameter is required")

        with (
            guard_quel3_execution(f"qubit spectroscopy of {label}"),
            quel3_sweep_port_workaround(exp, label),
            self._modified_qubit_readout_frequencies(
                exp,
                qubit_label=label,
                frequency_overrides={"R" + label: float(readout_freq_param.value)},
            ),
        ):

            def measure(readout_amplitude: float, frequency_range: Any) -> Any:
                return exp.qubit_spectroscopy(
                    label,
                    simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                    frequency_range=frequency_range,
                    power_range=self.run_parameters["power_range"].get_value(),
                    readout_amplitude=readout_amplitude,
                    readout_frequency=readout_freq_param.value,
                    n_shots=self.run_parameters["shots"].get_value(),
                    shot_interval=self.run_parameters["interval"].get_value(),
                )

            readout_amplitude = self._get_readout_amplitude_value()
            frequency_range = self._frequency_range()
            result = self._recover_f01(
                exp,
                qid,
                label,
                measure(readout_amplitude, frequency_range),
                readout_amplitude=readout_amplitude,
                frequency_range=frequency_range,
                measure=measure,
            )

        if qid in self._full_band_qids:
            # Recorded after run, so the execution names the full band that found f01.
            self.run_parameters["frequency_range"].value = self._resolved_frequency_ranges[qid]
        self.save_calibration(backend)

        return RunResult(raw_result={} if result is None else {label: result})

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits.

        Note: batch_run does not support calibration input overrides.
        Use individual run() calls if you need per-qubit parameter customization.
        Each qubit is measured with its own stored readout amplitude, readout
        frequency and window sweep; a qubit whose inputs cannot be resolved is
        not measured and fails alone in ``postprocess``.
        With ``multiplex_qubits``, see ``_run_multiplexed_batch``.
        """
        if self._run_value("multiplex_qubits"):
            return self._run_multiplexed_batch(backend, qids)
        exp = self.get_experiment(backend)
        results = {}
        for qid, values in self._resolved_batch_inputs(backend, qids).items():
            label = self.get_qubit_label(backend, qid)

            def measure(
                amplitude: float, frequency_range: Any, label: str = label, values: Any = values
            ) -> Any:
                with (
                    guard_quel3_execution(f"qubit spectroscopy of {label}"),
                    quel3_sweep_port_workaround(exp, label),
                    self._modified_qubit_readout_frequencies(
                        exp,
                        qubit_label=label,
                        frequency_overrides={"R" + label: values.readout_frequency},
                    ),
                ):
                    return exp.qubit_spectroscopy(
                        label,
                        simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                        frequency_range=frequency_range,
                        power_range=self.run_parameters["power_range"].get_value(),
                        readout_amplitude=amplitude,
                        readout_frequency=values.readout_frequency,
                        n_shots=self.run_parameters["shots"].get_value(),
                        shot_interval=self.run_parameters["interval"].get_value(),
                    )

            frequency_range = self._batch_frequency_range(exp, qid, label, values)
            recovered = self._recover_f01(
                exp,
                qid,
                label,
                measure(values.readout_amplitude, frequency_range),
                readout_amplitude=values.readout_amplitude,
                frequency_range=frequency_range,
                measure=measure,
            )
            if recovered is not None:
                results[label] = recovered
        self.save_calibration(backend)
        return RunResult(raw_result=results)

    def _resolved_batch_inputs(
        self, backend: QubexBackend, qids: list[str]
    ) -> dict[str, SpectroscopyInputs]:
        """Each qid's stored inputs; a qid whose inputs fail is left to fail in postprocess."""
        for qid in qids:
            if qid not in self._batch_qubit_inputs and qid not in self._batch_input_errors:
                self._resolve_qubit_inputs(backend, qid)
        return {
            qid: self._batch_qubit_inputs[qid] for qid in qids if qid in self._batch_qubit_inputs
        }

    def _run_multiplexed_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure every MUX's qubits together, a readout-band pair of each MUX at a time.

        Each qubit's inputs and frequency window come from its stored
        calibration, as ``run`` resolves them in preprocess, and its sweep is
        resolved as ``resolve_run_parameters`` would for that window. A qubit
        whose inputs cannot be resolved is left out of the measurement and fails
        alone in ``postprocess``.
        """
        exp = self.get_experiment(backend)
        labels = {qid: self.get_qubit_label(backend, qid) for qid in qids}
        inputs = self._resolved_batch_inputs(backend, qids)
        frequency_ranges = {
            labels[qid]: self._batch_frequency_range(exp, qid, labels[qid], values)
            for qid, values in inputs.items()
        }

        results: dict[str, Any] = {}
        units, slots = mux_units(backend, list(inputs)) if inputs else ([], {})

        def measure_unit(
            unit: list[str],
            amplitudes: dict[str, float],
            sweeps: dict[str, Any],
            groups: list[list[str]] | None = None,
        ) -> dict[str, Any]:
            return multiplexed_multi_qubit_spectroscopy(
                exp,
                [labels[qid] for qid in unit],
                power_range=self.run_parameters["power_range"].get_value(),
                frequency_ranges={labels[qid]: sweeps[qid] for qid in unit},
                readout_amplitudes={labels[qid]: amplitudes[qid] for qid in unit},
                readout_frequencies={labels[qid]: inputs[qid].readout_frequency for qid in unit},
                simultaneous_drive=bool(self.run_parameters["simultaneous_drive"].get_value()),
                shots=int(self.run_parameters["shots"].get_value()),
                interval=float(self.run_parameters["interval"].get_value()),
                max_readout_span_ghz=self._max_readout_span(exp),
                allow_adjacent=bool(self._run_value("allow_adjacent_multiplex")),
                mux_slots={labels[qid]: slots[qid] for qid in unit if qid in slots} or None,
                drive_context=lambda targets: quel3_sweep_ports_workaround(exp, targets),
                mux_units=None if groups is None else [[labels[q] for q in g] for g in groups],
            )

        initial_amplitudes = {qid: values.readout_amplitude for qid, values in inputs.items()}
        initial_sweeps = {qid: frequency_ranges[labels[qid]] for qid in inputs}
        if units:
            # One scan over every MUX: wave w measures readout pair w of each MUX.
            flat = [qid for unit in units for qid in unit]
            results.update(measure_unit(flat, initial_amplitudes, initial_sweeps, units))

        # Recovery re-measures a failing qubit alone, so passing qubits are not swept again.
        for qid, values in inputs.items():
            label = labels[qid]

            def measure(amplitude: float, frequency_range: Any, qid: str = qid) -> Any:
                return measure_unit([qid], {qid: amplitude}, {qid: frequency_range})[labels[qid]]

            recovered = self._recover_f01(
                exp,
                qid,
                label,
                results.pop(label, None),
                readout_amplitude=values.readout_amplitude,
                frequency_range=initial_sweeps[qid],
                measure=measure,
            )
            if recovered is not None:
                results[label] = recovered
        self.save_calibration(backend)
        return RunResult(raw_result=results)

    def _recover_f01(
        self,
        exp: Any,
        qid: str,
        label: str,
        result: Any,
        *,
        readout_amplitude: float,
        frequency_range: Any,
        measure: Callable[[float, Any], Any],
    ) -> Any | None:
        """``qid``'s spectroscopy result after any recovery retries its missing f01 needs.

        A result without a figure, or an error while estimating or re-measuring, fails
        ``qid`` alone: it is recorded for ``postprocess``, so a batch keeps the other
        qubits' results and goes on measuring. The first sweep is still returned when it
        has a figure, for diagnosis; otherwise None is. A QuEL-3 port left unrestored
        is not qubit-local, so ``Quel3PortRestoreError`` propagates and aborts the batch, as
        does any error that left the hardware state unknown (``Quel3HardwareStateError``,
        Qubex's ``Quel3ExecutionOutcomeUnknown``) and any cancellation.
        """
        self._full_band_qids.discard(qid)
        self._f01_estimates.pop(qid, None)
        self._qubit_errors.pop(qid, None)

        def estimate(attempt: Any) -> F01Estimate:
            raw_fig = _spectroscopy_figure(attempt)
            if raw_fig is None:
                raise ValueError("no spectroscopy figure in the result")
            return estimate_f01(
                raw_fig, self._analysis_config, retry_with_trim=self._retry_with_trim, qid=qid
            )

        offset_db = self._retry_option("retry_readout_power_offset_db")
        retry_full_band = _strict_bool(
            "retry_full_band_on_window_miss",
            self._retry_option("retry_full_band_on_window_miss"),
        )
        try:
            recovery = recover_f01(
                qid=qid,
                initial_result=result,
                readout_amplitude=readout_amplitude,
                frequency_range=frequency_range,
                readout_offset_db=None if offset_db is None else float(offset_db),
                full_band_range=(
                    self._full_band_retry_range(exp, qid, label) if retry_full_band else None
                ),
                measure=measure,
                estimate=estimate,
            )
        except Exception as error:
            if _ends_batch(error):
                raise
            self._qubit_errors[qid] = f"CheckQubitSpectroscopy for {label}: {error}"
            logger.warning("f01 recovery failed for qid=%s", qid, exc_info=True)
            run_logger(logger).error(self._qubit_errors[qid])
            return result if _spectroscopy_figure(result) is not None else None
        if recovery.estimate is not None:
            self._f01_estimates[qid] = (_spectroscopy_figure(recovery.result), recovery.estimate)
        if recovery.full_band_range is not None:
            self._resolved_frequency_ranges[qid] = recovery.full_band_range
            self._full_band_qids.add(qid)
        return recovery.result

    def post_batch_run_parameters(self, qid: str) -> dict[str, RunParameterModel] | None:
        """``qid``'s run parameters with the full band it was re-measured on, if it was.

        The executor recorded every qid's narrowed sweep before ``batch_run``; only a qubit
        a full-band retry recovered is recorded again, with the sweep that found its f01.
        """
        resolved = self._resolved_frequency_ranges.get(qid)
        if qid not in self._full_band_qids or resolved is None:
            return None
        parameters = copy.deepcopy(self.run_parameters)
        parameters["frequency_range"].value = resolved
        return parameters

    def _full_band_retry_range(
        self, exp: Any, qid: str, label: str
    ) -> tuple[float, float, float] | None:
        """The control-box band, when ``qid``'s sweep was QDash's narrowing of it to a window.

        An explicit or recorded ``frequency_range`` is what the user asked for, so it is
        never widened.
        """
        resolved = self._resolved_frequency_ranges.get(qid)
        if not self._auto_resolved_frequency_range or resolved is None:
            return None
        full_band = auto_frequency_range(exp, label, None, None)
        return None if full_band == resolved else full_band

    def _resolve_qubit_inputs(self, backend: QubexBackend, qid: str) -> None:
        """Resolve ``qid``'s stored inputs, or record why they cannot be resolved."""
        self._batch_qubit_inputs.pop(qid, None)
        self._batch_input_errors.pop(qid, None)
        try:
            self._batch_qubit_inputs[qid] = self._batch_inputs(backend, qid)
        except ValueError as error:
            label = self.get_qubit_label(backend, qid)
            self._batch_input_errors[qid] = f"CheckQubitSpectroscopy inputs for {label}: {error}"
            run_logger(logger).error(self._batch_input_errors[qid])

    def _batch_inputs(self, backend: QubexBackend, qid: str) -> SpectroscopyInputs:
        values = resolve_batch_inputs(
            self.__class__.input_spec,
            backend,
            qid,
            from_snapshot=self.input_parameters_from_snapshot,
        )
        return SpectroscopyInputs(
            readout_frequency=required(values, "readout_frequency"),
            readout_amplitude=required(values, "readout_amplitude"),
            window_min=values["qubit_frequency_window_min"],
            window_max=values["qubit_frequency_window_max"],
        )

    def _batch_frequency_range(
        self, exp: Any, qid: str, label: str, inputs: SpectroscopyInputs
    ) -> Any:
        """``qid``'s sweep: an explicit override, else its window snapped to the box grid.

        The auto-resolved sweep is the one ``resolve_run_parameters`` recorded
        for ``qid`` after ``prepare_batch_inputs``: both come from ``inputs``.
        """
        explicit = self.run_parameters["frequency_range"]
        if explicit.value is not None and not self._auto_resolved_frequency_range:
            return explicit.get_value()
        resolved = auto_frequency_range(exp, label, inputs.window_min, inputs.window_max)
        self._resolved_frequency_ranges[qid] = resolved
        return np.arange(*resolved)


_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


def _strict_bool(name: str, value: Any) -> bool:
    """``value`` as a bool, parsing string booleans instead of trusting ``bool("false")``."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_STRINGS:
            return True
        if normalized in _FALSE_STRINGS:
            return False
        raise ValueError(f"{name} must be a boolean, got {value!r}")
    if isinstance(value, (int, np.integer)) and value in (0, 1):
        return bool(value)
    raise ValueError(f"{name} must be a boolean, got {value!r}")


def _spectroscopy_figure(result: Any) -> "go.Figure | None":
    """The heatmap figure of one spectroscopy result, or None when it has none."""
    if not isinstance(result, Mapping) or "fig" not in result:
        return None
    return cast("go.Figure", result["fig"])


def _is_cancellation(error: BaseException) -> bool:
    """Whether ``error``, an error it was raised from or during, or a group member cancels the run.

    Prefect's ``CancelledRun`` is matched by class name, as QDash core matches it,
    so the check needs no Prefect import and works when Prefect is stubbed.
    """
    return any(
        isinstance(linked, (concurrent.futures.CancelledError, asyncio.CancelledError))
        or any(cls.__name__ == "CancelledRun" for cls in type(linked).__mro__)
        for linked in linked_errors(error)
    )


def _ends_batch(error: BaseException) -> bool:
    """Whether ``error`` must propagate instead of failing one qubit's recovery.

    A cancellation ends the run, and an error that left the hardware state
    unknown makes every later measurement untrustworthy.
    """
    return aborts_hardware_use(error) or _is_cancellation(error)
