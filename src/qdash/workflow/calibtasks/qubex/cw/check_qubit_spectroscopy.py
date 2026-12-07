import copy
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
from qubex.experiment.experiment_constants import DEFAULT_SHOTS
from typing_extensions import override

from qdash.analysis.spectroscopy import (
    EstimateQubitFrequencyConfig,
    compute_coarse_control_amplitude,
    estimate_and_mark_qubit_figure,
    mark_coarse_control_amplitude,
)
from qdash.common.units import Unit
from qdash.common.visualization.figure_metadata import set_figure_role
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
    TaskWarning,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.quality_warnings import frequency_edge_warning
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._multiplexed_cw import multiplexed_multi_qubit_spectroscopy
from qdash.workflow.calibtasks.qubex._multiplexed_sweep import DEFAULT_MAX_READOUT_SPAN_GHZ
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.calibtasks.qubex.batch_inputs import (
    mux_units,
    required,
    resolve_batch_inputs,
)
from qdash.workflow.calibtasks.qubex.quel3_workarounds import (
    quel3_sweep_port_workaround,
    quel3_sweep_ports_workaround,
)
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    import plotly.graph_objs as go

logger = logging.getLogger(__name__)

DEFAULT_QUBIT_SPECTROSCOPY_INTERVAL = 1024.0
# An f01 peak at or below this quality level is reported as a low-quality result.
LOW_QUALITY_LEVEL = 2


def _snap_grid_index(index: float) -> float:
    """Absorb binary floating-point error in a grid index, keeping real offsets.

    ``4.8 / 0.005`` evaluates to 959.999..., which a bare floor would widen by
    one step, while ``4.805000001 / 0.005`` is a genuine offset above a grid
    point that must still ceil to the next step.
    """
    nearest = round(index)
    if math.isclose(index, nearest, rel_tol=1e-12, abs_tol=1e-12):
        return float(nearest)
    return index


def _sweep_bounds(sweep_of: Callable[[], Any]) -> tuple[float, float] | None:
    """The first and last frequency of a sweep, or None when there is no usable one."""
    try:
        freq_range = sweep_of()
        if freq_range is None:
            return None
        sweep = np.asarray(freq_range, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    if sweep.size == 0:
        return None
    return float(sweep[0]), float(sweep[-1])


@dataclass(frozen=True)
class _SpectroscopyInputs:
    """One qubit's resolved calibration inputs for a multiplexed batch."""

    readout_frequency: float
    readout_amplitude: float
    window_min: float | None
    window_max: float | None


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
            " estimate is reported only in logs and figures. With multiplex_qubits (Beta), the "
            "qubits of one MUX are measured together, a readout-band pair at a time."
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
            default=DEFAULT_MAX_READOUT_SPAN_GHZ,
            description=(
                "Largest readout frequency span in GHz of qubits measured together when "
                "multiplex_qubits is true; a wider pair is measured one qubit at a time. The "
                "default 0.375 GHz fits QuEL-1's +/-200 MHz AWG range around a centered carrier."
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
        self._batch_qubit_inputs: dict[str, _SpectroscopyInputs] = {}
        self._batch_input_errors: dict[str, str] = {}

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
        result = run_result.raw_result
        raw_fig = cast("go.Figure", result[label]["fig"])

        # Estimate qubit frequency and create marked figure
        estimated_frequency = 0.0
        estimated_anharmonicity: float | None = None
        estimated_repr_db: float | None = None
        estimated_quality_level: int | None = None
        marked_fig = None
        try:
            marked_fig, freq_result = estimate_and_mark_qubit_figure(
                raw_fig, self._analysis_config, retry_with_trim=self._retry_with_trim
            )

            if freq_result.f01 is not None:
                estimated_frequency = freq_result.f01.frequency
                estimated_repr_db = freq_result.f01.repr_db
                estimated_quality_level = freq_result.f01.quality_level
                quality_level = freq_result.f01.quality_level

                # The run logger forwards these to the Prefect UI
                if quality_level <= 2:
                    run_logger(logger).warning(
                        f"Low quality qubit frequency for qid={qid}: "
                        f"f01={estimated_frequency:.6f} GHz (quality_level={quality_level}/5)"
                    )
                else:
                    run_logger(logger).info(
                        f"Estimated qubit frequency for qid={qid}: "
                        f"f01={estimated_frequency:.6f} GHz (quality_level={quality_level}/5)"
                    )

                if freq_result.f12 is not None:
                    run_logger(logger).info(
                        f"Estimated f12 frequency for qid={qid}: "
                        f"{freq_result.f12.frequency:.6f} GHz"
                    )
                    # The second peak is the two-photon f02/2 line: α = 2 * (f02/2 - f01)
                    estimated_anharmonicity = freq_result.anharmonicity
                    if estimated_anharmonicity is not None:
                        run_logger(logger).info(
                            f"Estimated anharmonicity for qid={qid}: "
                            f"{estimated_anharmonicity:.6f} GHz ({estimated_anharmonicity * 1000:.1f} MHz)"
                        )
            else:
                run_logger(logger).warning(
                    f"Failed to detect qubit frequency for qid={qid}: no f01 peak found"
                )
        except Exception:
            logger.warning(
                "Failed to estimate qubit frequency for qid=%s",
                qid,
                exc_info=True,
            )

        # Return the marked figure first (annotated frequencies are the most
        # useful for review), then the raw figure.
        set_figure_role(raw_fig, "raw")
        figures: list[go.Figure] = []
        if marked_fig is not None:
            set_figure_role(marked_fig, "marked")
            figures.append(marked_fig)
        figures.append(raw_fig)

        # Create a deep copy of output_parameters to avoid sharing state
        output_params_copy = copy.deepcopy(self.output_parameters)
        output_params_copy["coarse_qubit_frequency"].value = estimated_frequency
        if estimated_repr_db is not None:
            output_params_copy["f01_repr_db"].value = estimated_repr_db
            coarse_control_amplitude, coarse_control_marker_db = (
                self._compute_coarse_control_amplitude(estimated_repr_db)
            )
            output_params_copy["coarse_control_amplitude"].value = coarse_control_amplitude
            if marked_fig is not None:
                mark_coarse_control_amplitude(
                    marked_fig, coarse_control_amplitude, coarse_control_marker_db
                )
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

        # Validate qubit frequency range.
        # We still return figures so they are saved before the task is marked failed.
        # Invalid outputs are excluded so they are not persisted to the DB.
        if estimated_frequency < 2.5:
            error_msg = (
                f"Qubit frequency too low for qid={qid}: {estimated_frequency:.6f} GHz < 2.5 GHz"
            )
            run_logger(logger).error(error_msg)
            return PostProcessResult(
                output_parameters={},
                figures=figures,
                validation_error=error_msg,
            )

        return PostProcessResult(
            output_parameters=output_params_copy,
            figures=figures,
            warnings=self._quality_warnings(qid, estimated_frequency, estimated_quality_level),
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
        """
        resolved = self._resolved_frequency_ranges.get(qid)
        if resolved is None:
            explicit = _sweep_bounds(self._frequency_range)
            if explicit is not None:
                return explicit
        low, high = self._window_inputs(qid)
        if low is not None and high is not None and high > low:
            return low, high
        # A sweep resolved from the control box alone; None when Qubex chose it.
        return _sweep_bounds(lambda: self._frequency_range_for(qid))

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
        """With ``multiplex_qubits``, resolve ``qid``'s stored inputs before its sweep is recorded.

        ``resolve_run_parameters`` then narrows ``qid``'s recorded
        ``frequency_range`` to its own window, the sweep ``batch_run`` measures.
        """
        if self._run_value("multiplex_qubits"):
            self._resolve_qubit_inputs(backend, qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Populate the effective device-specific sweep before it is recorded."""
        super().resolve_run_parameters(backend, qid)
        parameter = self.run_parameters["frequency_range"]
        if parameter.value is not None and not self._auto_resolved_frequency_range:
            return

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resolved_range = self._auto_frequency_range(exp, label, *self._window_inputs(qid))

        self._auto_resolved_frequency_range = True
        self._resolved_frequency_ranges[qid] = resolved_range
        parameter.value = resolved_range

    @staticmethod
    def _auto_frequency_range(
        exp: Any, label: str, win_min: float | None, win_max: float | None
    ) -> tuple[float, float, float]:
        """The control box's default sweep, narrowed to the window snapped to its grid."""
        box = exp.ctx.experiment_system.get_control_box_for_qubit(label)
        box_start, box_stop, box_step = (
            float(v) for v in box.traits.default_control_frequency_range
        )

        resolved_range = (box_start, box_stop, box_step)
        if win_min is not None and win_max is not None and win_max > win_min and box_step > 0:
            start_index = math.floor(_snap_grid_index(win_min / box_step))
            stop_index = math.ceil(_snap_grid_index(win_max / box_step))
            snapped_start = round(start_index * box_step, 6)
            snapped_stop = round(stop_index * box_step, 6)
            if snapped_stop > snapped_start + box_step:
                resolved_range = (snapped_start, snapped_stop, box_step)
        return resolved_range

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        readout_freq_param = self.input_parameters["readout_frequency"]
        if readout_freq_param is None or readout_freq_param.value is None:
            raise ValueError("readout_frequency input parameter is required")

        with (
            quel3_sweep_port_workaround(exp, label),
            self._modified_qubit_readout_frequencies(
                exp,
                qubit_label=label,
                frequency_overrides={"R" + label: float(readout_freq_param.value)},
            ),
        ):
            result = exp.qubit_spectroscopy(
                label,
                simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                frequency_range=self._frequency_range(),
                power_range=self.run_parameters["power_range"].get_value(),
                readout_amplitude=self._get_readout_amplitude_value(),
                readout_frequency=readout_freq_param.value,
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
            )

        self.save_calibration(backend)

        return RunResult(raw_result={label: result})

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits.

        Note: batch_run does not support calibration input overrides.
        Use individual run() calls if you need per-qubit parameter customization.
        With ``multiplex_qubits``, see ``_run_multiplexed_batch``.
        """
        if self._run_value("multiplex_qubits"):
            return self._run_multiplexed_batch(backend, qids)
        exp = self.get_experiment(backend)
        labels = [self.get_qubit_label(backend, qid) for qid in qids]
        readout_amplitude = self._get_readout_amplitude_value()
        results = {}
        for qid, label in zip(qids, labels, strict=True):
            with quel3_sweep_port_workaround(exp, label):
                result = exp.qubit_spectroscopy(
                    label,
                    simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                    frequency_range=self._frequency_range_for(qid),
                    power_range=self.run_parameters["power_range"].get_value(),
                    readout_amplitude=readout_amplitude,
                    n_shots=self.run_parameters["shots"].get_value(),
                    shot_interval=self.run_parameters["interval"].get_value(),
                )
            results[label] = result
        self.save_calibration(backend)
        return RunResult(raw_result=results)

    def _run_multiplexed_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure each MUX's qubits together, a readout-band pair at a time.

        Each qubit's inputs and frequency window come from its stored
        calibration, as ``run`` resolves them in preprocess, and its sweep is
        resolved as ``resolve_run_parameters`` would for that window. A qubit
        whose inputs cannot be resolved is left out of the measurement and fails
        alone in ``postprocess``.
        """
        exp = self.get_experiment(backend)
        labels = {qid: self.get_qubit_label(backend, qid) for qid in qids}
        for qid in qids:
            if qid not in self._batch_qubit_inputs and qid not in self._batch_input_errors:
                self._resolve_qubit_inputs(backend, qid)
        inputs = {
            qid: self._batch_qubit_inputs[qid] for qid in qids if qid in self._batch_qubit_inputs
        }
        frequency_ranges = {
            labels[qid]: self._batch_frequency_range(exp, qid, labels[qid], values)
            for qid, values in inputs.items()
        }

        results: dict[str, Any] = {}
        units, slots = mux_units(backend, list(inputs)) if inputs else ([], {})
        for unit in units:
            unit_labels = [labels[qid] for qid in unit]
            results.update(
                multiplexed_multi_qubit_spectroscopy(
                    exp,
                    unit_labels,
                    power_range=self.run_parameters["power_range"].get_value(),
                    frequency_ranges={label: frequency_ranges[label] for label in unit_labels},
                    readout_amplitudes={labels[qid]: inputs[qid].readout_amplitude for qid in unit},
                    readout_frequencies={
                        labels[qid]: inputs[qid].readout_frequency for qid in unit
                    },
                    simultaneous_drive=bool(self.run_parameters["simultaneous_drive"].get_value()),
                    shots=int(self.run_parameters["shots"].get_value()),
                    interval=float(self.run_parameters["interval"].get_value()),
                    max_readout_span_ghz=float(self._run_value("max_readout_span_ghz")),
                    allow_adjacent=bool(self._run_value("allow_adjacent_multiplex")),
                    mux_slots=(
                        {labels[qid]: slots[qid] for qid in unit} if unit[0] in slots else None
                    ),
                    drive_context=lambda targets: quel3_sweep_ports_workaround(exp, targets),
                )
            )
        self.save_calibration(backend)
        return RunResult(raw_result=results)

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

    def _batch_inputs(self, backend: QubexBackend, qid: str) -> _SpectroscopyInputs:
        values = resolve_batch_inputs(
            self.__class__.input_spec,
            backend,
            qid,
            from_snapshot=self.input_parameters_from_snapshot,
        )
        return _SpectroscopyInputs(
            readout_frequency=required(values, "readout_frequency"),
            readout_amplitude=required(values, "readout_amplitude"),
            window_min=values["qubit_frequency_window_min"],
            window_max=values["qubit_frequency_window_max"],
        )

    def _batch_frequency_range(
        self, exp: Any, qid: str, label: str, inputs: _SpectroscopyInputs
    ) -> Any:
        """``qid``'s sweep: an explicit override, else its window snapped to the box grid.

        The auto-resolved sweep is the one ``resolve_run_parameters`` recorded
        for ``qid`` after ``prepare_batch_inputs``: both come from ``inputs``.
        """
        explicit = self.run_parameters["frequency_range"]
        if explicit.value is not None and not self._auto_resolved_frequency_range:
            return explicit.get_value()
        resolved = self._auto_frequency_range(exp, label, inputs.window_min, inputs.window_max)
        self._resolved_frequency_ranges[qid] = resolved
        return np.arange(*resolved)
