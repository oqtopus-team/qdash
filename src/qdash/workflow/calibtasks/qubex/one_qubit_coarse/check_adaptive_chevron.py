import logging
import math
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, ClassVar, cast

import plotly.graph_objects as go
from qubex.contrib.experiment import estimate_qubit_frequency_from_chevron_adaptive
from qubex.experiment.experiment_constants import DEFAULT_INTERVAL, DEFAULT_SHOTS
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._multiplexed_chevron import (
    multiplexed_adaptive_chevron,
    temporary_readout_amplitudes,
)
from qdash.workflow.calibtasks.qubex._multiplexed_sweep import DEFAULT_MAX_READOUT_SPAN_GHZ
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
)
from qdash.workflow.calibtasks.qubex.cw.check_control_amplitude import retry_amplitudes
from qdash.workflow.calibtasks.qubex.input_loading import (
    populate_input_parameters,
    qubit_role_data_sources,
)
from qdash.workflow.calibtasks.qubex.validation import finite_value_error, first_validation_error
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.logging_config import run_logger

logger = logging.getLogger(__name__)

DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO = 5.0
CONTROL_AMPLITUDE_MIN = 1e-4
CONTROL_AMPLITUDE_MAX = 1.0
# A fitted amplitude at or below this comes from a spurious matched-transform arc,
# not a Rabi oscillation; real qubits sit an order of magnitude higher.
MINIMUM_VALID_CONTROL_AMPLITUDE = 1e-3
DEFAULT_RETRY_POWER_OFFSETS_DB = (10.0, 20.0)
# Run parameters added after snapshots of this task were first recorded.
SNAPSHOT_DEFAULTED_RUN_PARAMETERS = (
    "retry_power_offsets_db",
    "multiplex_qubits",
    "max_readout_span_ghz",
    "allow_adjacent_multiplex",
)
# Per-target payload keys of an adaptive chevron result, merged qubit by qubit.
_PER_TARGET_KEYS = (
    "results",
    "search_results",
    "resonant_frequencies",
    "target_amplitudes",
    "peak_background_rms_ratios",
)

Attempt = tuple[float, dict[str, Any], str | None]
# Qubex's default bounds for the search-to-final amplitude rescale.
QUBEX_TARGET_AMPLITUDE_SCALE_MIN = 0.1
QUBEX_TARGET_AMPLITUDE_SCALE_MAX = 10.0


def _finite(value: Any) -> float | None:
    """``value`` as a float when it is a finite number, else None."""
    return None if finite_value_error(value, "value") is not None else float(value)


@dataclass(frozen=True)
class _ChevronInputs:
    """One qubit's resolved calibration inputs for a batch adaptive chevron."""

    control_frequency: float
    readout_frequency: float
    readout_amplitude: float
    control_amplitude: float


class CheckAdaptiveChevron(QubexTask):
    """Estimate qubit frequency and control amplitude with an adaptive Chevron."""

    name: str = "CheckAdaptiveChevron"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures a coarse chevron (drive detuning versus pulse duration) over a wide "
            "window, extends the search to the side bands when the peak is weak, then "
            "remeasures a regular chevron with a rescaled amplitude. Qubex's matched-transform "
            "analysis gives qubit_frequency (also published as control_frequency) and "
            "control_amplitude. When a result fails validation (weak peak or a spurious "
            "low-amplitude arc), the measurement is repeated at higher drive powers "
            "(retry_power_offsets_db), stopping at the first pass. With multiplex_qubits (Beta), "
            "the qubits of one MUX are measured together, a readout-band pair at a time."
        ),
        when_to_use=(
            "Run it at the end of bring-up when the qubit frequency is known only to tens of "
            "MHz. Use CheckChevron instead when the frequency is already within its fixed ±50 "
            "MHz window."
        ),
        prerequisites=(
            (
                "control_frequency (or coarse_qubit_frequency), readout_frequency (or "
                "resonator_frequency), readout_amplitude, and coarse_control_amplitude are "
                "stored, normally by CheckQubitSpectroscopy and CheckControlAmplitude."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("coarse_qubit_frequency",)),
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude,
        params.coarse_control_amplitude.required(
            greater_than_or_equal=CONTROL_AMPLITUDE_MIN, less_than_or_equal=CONTROL_AMPLITUDE_MAX
        ).with_description("Coarse control pulse amplitude"),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS // 4,
            description="Number of shots for adaptive chevron search and final sweeps",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
        "minimum_peak_background_rms_ratio": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=DEFAULT_MINIMUM_PEAK_BACKGROUND_RMS_RATIO,
            description="Minimum final peak/background RMS ratio required to accept the result",
        ),
        "retry_power_offsets_db": RunParameterSpec(
            unit=Unit.dB,
            value_type="list",
            default=DEFAULT_RETRY_POWER_OFFSETS_DB,
            description=(
                "Drive-power offsets in dB above coarse_control_amplitude, tried in order "
                "only while no attempt passes validation. Amplitudes are capped at 1.0 a.u. "
                "and repeated amplitudes are skipped. Empty measures once."
            ),
        ),
        "multiplex_qubits": RunParameterSpec(
            unit=Unit.none,
            value_type="bool",
            default=False,
            description=(
                "Beta. Measure the qubits of one MUX together, a readout-band pair at a time "
                "(diagonal MUX slots first), through a temporary QDash-side shim. Steps then "
                "run this call as one batch per MUX; drive-power retries rerun only the "
                "qubits that failed. False measures one qubit at a time."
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
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.publish("qubit_frequency", "control_frequency").with_description(
            "Qubit bare frequency estimated by adaptive Chevron analysis"
        ),
        params.control_amplitude.with_description(
            "Control pulse amplitude estimated by adaptive Chevron"
        ),
    )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        if not isinstance(result, Mapping):
            raise TypeError(
                "estimate_qubit_frequency_from_chevron_adaptive returned "
                f"unsupported data type: {type(result).__name__}"
            )

        resonant_frequency = self._target_value(result, "resonant_frequencies", label)
        target_amplitude = self._target_value(result, "target_amplitudes", label)

        frequency_value_error = finite_value_error(
            resonant_frequency,
            f"CheckAdaptiveChevron qubit frequency for {label}",
        )
        target_amplitude_error = self._amplitude_error(
            target_amplitude, f"CheckAdaptiveChevron target control amplitude for {label}"
        )

        resonant_frequency_value = (
            float(cast("int | float | str", resonant_frequency))
            if frequency_value_error is None
            else None
        )
        target_amplitude_value = (
            min(
                max(
                    float(cast("int | float | str", target_amplitude)),
                    CONTROL_AMPLITUDE_MIN,
                ),
                CONTROL_AMPLITUDE_MAX,
            )
            if target_amplitude_error is None
            else None
        )
        self.output_parameters["qubit_frequency"].value = resonant_frequency_value
        self.output_parameters["control_amplitude"].value = target_amplitude_value
        output_parameters = self.attach_execution_id(execution_id)

        figures = self._build_figures(result, label, resonant_frequency_value)
        validation_error = self._validation_error(result, label)
        if validation_error is not None:
            run_logger(logger).error(validation_error)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = exp.get_qubit_label(int(qid))

        readout_frequency = self.input_parameters["readout_frequency"]
        control_frequency = self.input_parameters["control_frequency"]
        readout_amplitude = self.input_parameters["readout_amplitude"]
        if readout_frequency is None:
            raise RuntimeError("readout_frequency is not set")
        if control_frequency is None:
            raise RuntimeError("control_frequency is not set")
        if control_frequency.value is None:
            raise ValueError("control_frequency input parameter is required")
        if readout_frequency.value is None:
            raise ValueError("readout_frequency input parameter is required")
        if readout_amplitude is None or readout_amplitude.value is None:
            raise ValueError("readout_amplitude input parameter is required")
        control_freq = float(control_frequency.value)
        readout_freq = float(readout_frequency.value)
        readout_amp = float(readout_amplitude.value)

        control_amplitude = self.input_parameters["coarse_control_amplitude"].value
        if control_amplitude is None:
            raise ValueError("coarse_control_amplitude input parameter is required")
        ctrl_amp_value = float(control_amplitude)

        run_logger(logger).info(
            f"[run] CheckAdaptiveChevron params for {label}: "
            f"coarse_control_amplitude={ctrl_amp_value}, "
            f"control_frequency={control_freq}, "
            f"readout_amplitude={readout_amp}, "
            f"readout_frequency={readout_freq}"
        )

        amplitudes = retry_amplitudes(ctrl_amp_value, self._retry_power_offsets_db())

        exp.params.readout_amplitude[label] = readout_amp
        attempts: list[tuple[float, dict[str, Any], str | None]] = []
        with self._modified_qubit_readout_frequencies(
            exp,
            qubit_label=label,
            frequency_overrides={label: control_freq, "R" + label: readout_freq},
        ):
            for amplitude in amplitudes:
                attempt_result = self._run_adaptive_chevron(
                    exp=exp,
                    label=label,
                    qubit_frequency=control_freq,
                    control_amplitude=amplitude,
                )
                error = self._validation_error(attempt_result, label)
                attempts.append((amplitude, attempt_result, error))
                run_logger(logger).info(
                    f"[run] CheckAdaptiveChevron attempt for {label}: "
                    f"control_amplitude={amplitude:.6g}, "
                    "peak_background_rms_ratio="
                    f"{self._target_value(attempt_result, 'peak_background_rms_ratios', label)}, "
                    f"target_amplitude="
                    f"{self._target_value(attempt_result, 'target_amplitudes', label)}, "
                    f"{'accepted' if error is None else f'rejected ({error})'}"
                )
                if error is None:
                    break

        amplitude_used, result, _ = self._select_attempt(attempts, label)
        self.save_calibration(backend)
        result["control_amplitude_used"] = amplitude_used
        result["attempts"] = [
            self._attempt_summary(amplitude, attempt_result, error, label)
            for amplitude, attempt_result, error in attempts
        ]
        result["readout_amplitude_used"] = readout_amp
        return RunResult(raw_result=result)

    def _run_value(self, name: str) -> Any:
        """A run parameter's value, or its declared default when the snapshot lacks it."""
        parameter = self.run_parameters.get(name)
        if parameter is None:
            parameter = self.run_spec[name].create_model()
        return None if parameter.value is None else parameter.get_value()

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Restore run parameters that snapshots recorded before they existed lack."""
        super().resolve_run_parameters(backend, qid)
        for name in SNAPSHOT_DEFAULTED_RUN_PARAMETERS:
            if name not in self.run_parameters:
                self.run_parameters[name] = self.run_spec[name].create_model()

    def _retry_power_offsets_db(self) -> list[float]:
        offsets = self._run_value("retry_power_offsets_db")
        if offsets is None:
            return []
        values: list[float] = []
        for offset in offsets:
            # A negative offset would retry at a weaker drive, which cannot rescue a weak peak.
            error = finite_value_error(offset, "retry_power_offsets_db entry", minimum=0.0)
            if error is not None:
                raise ValueError(error)
            values.append(float(offset))
        return values

    def _validation_error(self, result: Mapping[str, Any], label: str) -> str | None:
        """The first reason ``result`` cannot be accepted, or None when it passes."""
        input_error = self._target_value(result, "input_errors", label)
        if input_error is not None:
            return str(input_error)
        resonant_frequency = self._target_value(result, "resonant_frequencies", label)
        target_amplitude = self._target_value(result, "target_amplitudes", label)
        peak_background_rms_ratio = self._target_value(result, "peak_background_rms_ratios", label)
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].value

        frequency_error = finite_value_error(
            resonant_frequency,
            f"CheckAdaptiveChevron qubit frequency for {label}",
            minimum=2.5,
        )
        threshold_error = finite_value_error(
            threshold,
            "minimum_peak_background_rms_ratio",
            minimum=0.0,
        )
        ratio_error = finite_value_error(
            peak_background_rms_ratio,
            f"CheckAdaptiveChevron peak/background RMS ratio for {label}",
            minimum=(
                float(cast("int | float | str", threshold)) if threshold_error is None else None
            ),
        )
        target_amplitude_error = self._amplitude_error(
            target_amplitude, f"CheckAdaptiveChevron target control amplitude for {label}"
        )
        return first_validation_error(
            frequency_error,
            threshold_error,
            ratio_error,
            target_amplitude_error,
        )

    def _select_attempt(
        self, attempts: list[tuple[float, dict[str, Any], str | None]], label: str
    ) -> tuple[float, dict[str, Any], str | None]:
        """The passing attempt, else the one with the strongest peak for diagnostics."""
        for attempt in attempts:
            if attempt[2] is None:
                return attempt

        def ratio(attempt: tuple[float, dict[str, Any], str | None]) -> float:
            value = _finite(self._target_value(attempt[1], "peak_background_rms_ratios", label))
            return -math.inf if value is None else value

        if all(ratio(attempt) == -math.inf for attempt in attempts):
            return attempts[-1]
        return max(attempts, key=ratio)

    def _attempt_summary(
        self, amplitude: float, result: Mapping[str, Any], error: str | None, label: str
    ) -> dict[str, Any]:
        return {
            "control_amplitude": amplitude,
            "resonant_frequency": _finite(
                self._target_value(result, "resonant_frequencies", label)
            ),
            "target_amplitude": _finite(self._target_value(result, "target_amplitudes", label)),
            "peak_background_rms_ratio": _finite(
                self._target_value(result, "peak_background_rms_ratios", label)
            ),
            "accepted": error is None,
            "reason": "accepted" if error is None else error,
        }

    def _run_adaptive_chevron(
        self,
        *,
        exp: Any,
        label: str,
        qubit_frequency: float,
        control_amplitude: float,
    ) -> dict[str, Any]:
        adaptive_result = estimate_qubit_frequency_from_chevron_adaptive(
            exp=exp,
            targets=[label],
            frequencies={label: qubit_frequency},
            amplitudes={label: control_amplitude},
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            target_amplitude_scale_bounds=self._target_amplitude_scale_bounds(control_amplitude),
            plot=False,
            save_image=False,
        )
        result_data = self._adaptive_result_data(adaptive_result)
        result_data["figures"] = getattr(adaptive_result, "figures", {})
        return result_data

    @staticmethod
    def _target_amplitude_scale_bounds(control_amplitude: float) -> tuple[float, float]:
        """Qubex's rescale bounds, capped so the rescaled amplitude stays within full scale.

        Qubex multiplies the search amplitude by the clipped scale without capping it at 1.0,
        so a saturated seed (e.g. 1.0 from CheckControlAmplitude) scaled up makes the final
        Rect pulse raise "magnitude of iq signal must not exceed 1".
        """
        if not control_amplitude > 0.0:
            raise ValueError(f"control_amplitude must be positive: {control_amplitude}")
        max_scale = min(QUBEX_TARGET_AMPLITUDE_SCALE_MAX, 1.0 / control_amplitude)
        # Keep the product at or below 1.0 even if rounding of 1.0 / a would overshoot it.
        if control_amplitude * max_scale > 1.0:
            max_scale = math.nextafter(max_scale, 0.0)
        return min(QUBEX_TARGET_AMPLITUDE_SCALE_MIN, max_scale), max_scale

    def _adaptive_result_data(self, adaptive_result: Any) -> dict[str, Any]:
        data = getattr(adaptive_result, "data", adaptive_result)
        if not isinstance(data, Mapping):
            raise TypeError(
                "estimate_qubit_frequency_from_chevron_adaptive returned "
                f"unsupported data type: {type(data).__name__}"
            )
        return dict(data)

    @staticmethod
    def _target_value(result: Mapping[str, Any], key: str, label: str) -> Any:
        values = result.get(key)
        if not isinstance(values, Mapping):
            return None
        return values.get(label)

    @staticmethod
    def _amplitude_error(value: Any, name: str) -> str | None:
        error = finite_value_error(value, name, minimum=0.0)
        if error is not None:
            return error
        if float(value) <= MINIMUM_VALID_CONTROL_AMPLITUDE:
            return (
                f"{name} must be above {MINIMUM_VALID_CONTROL_AMPLITUDE:g}: {value} "
                "(likely a spurious low-amplitude chevron arc)"
            )
        return None

    def _build_figures(
        self, result: Mapping[str, Any], label: str, resonant_frequency: float | None
    ) -> list[go.Figure]:
        figures_map = result.get("figures")
        if isinstance(figures_map, Mapping):
            preferred_keys = [
                f"{label}_measurement",
                f"{label}_transform",
                f"{label}_search_measurement",
                f"{label}_search_transform",
                f"{label}_rough_measurement",
                f"{label}_rough_transform",
            ]
            figures: list[go.Figure] = []
            # A batch result holds every qubit's figures; keep only this qubit's.
            ordered_keys = preferred_keys + [
                key
                for key in figures_map
                if isinstance(key, str)
                and key.startswith(f"{label}_")
                and key not in preferred_keys
            ]
            for key in ordered_keys:
                figure = figures_map.get(key)
                if figure is None:
                    continue
                figures.append(figure)
                if key == f"{label}_measurement" and resonant_frequency is not None:
                    marked_fig = go.Figure(figure)
                    marked_fig.add_vline(
                        x=resonant_frequency,
                        line_width=1,
                        line_color="red",
                        line_dash="dash",
                        annotation_text=f"f = {resonant_frequency:.6f} GHz",
                        annotation_position="top",
                        annotation_font_color="red",
                    )
                    figures.append(marked_fig)
            if figures:
                return figures

        fig_dict = result.get("fig")
        if isinstance(fig_dict, Mapping):
            base_fig = fig_dict.get(label)
            if base_fig is not None:
                if resonant_frequency is None:
                    return [base_fig]
                marked_fig = go.Figure(base_fig)
                marked_fig.add_vline(
                    x=resonant_frequency,
                    line_width=1,
                    line_color="red",
                    line_dash="dash",
                    annotation_text=f"f = {resonant_frequency:.6f} GHz",
                    annotation_position="top",
                    annotation_font_color="red",
                )
                return [base_fig, marked_fig]

        return []

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Measure ``qids`` together, retrying only the qubits that fail validation.

        Each qubit's inputs come from its stored calibration, as ``run`` resolves
        them in preprocess. With ``multiplex_qubits`` the qubits of each MUX are
        measured by ``multiplexed_adaptive_chevron``; otherwise each qubit runs the
        Qubex adaptive chevron on its own. A drive-power retry
        (``retry_power_offsets_db``) reruns only the qubits whose every attempt so
        far failed. ``postprocess`` then reads each qubit from the merged result.
        """
        exp = self.get_experiment(backend)
        labels = {qid: self.get_qubit_label(backend, qid) for qid in qids}
        inputs: dict[str, _ChevronInputs] = {}
        input_errors: dict[str, str] = {}
        for qid, label in labels.items():
            try:
                inputs[label] = self._batch_inputs(backend, qid)
            except ValueError as error:
                input_errors[label] = f"CheckAdaptiveChevron inputs for {label}: {error}"
                run_logger(logger).error(input_errors[label])

        units, qid_slots = self._measurement_units(
            backend, [qid for qid in qids if labels[qid] in inputs]
        )
        unit_labels = [[labels[qid] for qid in unit] for unit in units]
        slots = {labels[qid]: slot for qid, slot in qid_slots.items()}
        offsets = self._retry_power_offsets_db()
        plans = {
            label: retry_amplitudes(values.control_amplitude, offsets)
            for label, values in inputs.items()
        }
        attempts: dict[str, list[Attempt]] = {label: [] for label in inputs}
        pending = list(inputs)
        round_index = 0
        while pending:
            amplitudes = {
                label: plans[label][round_index]
                for label in pending
                if round_index < len(plans[label])
            }
            if not amplitudes:
                break
            result = self._measure_units(exp, unit_labels, inputs, amplitudes, slots)
            for label, amplitude in amplitudes.items():
                error = self._validation_error(result, label)
                attempts[label].append((amplitude, result, error))
                self._log_attempt(label, amplitude, result, error)
            pending = [label for label in amplitudes if attempts[label][-1][2] is not None]
            round_index += 1

        self.save_calibration(backend)
        return RunResult(raw_result=self._merged_result(attempts, inputs, input_errors))

    def _batch_inputs(self, backend: QubexBackend, qid: str) -> _ChevronInputs:
        """Resolve and validate one qubit's inputs from its stored calibration."""
        if self.input_parameters_from_snapshot:
            raise ValueError(
                "batch execution cannot replay per-qubit snapshot inputs; "
                "re-execute one qubit at a time"
            )
        declarations = self.__class__.input_spec
        resolved = {name: declaration.create_model() for name, declaration in declarations.items()}
        populate_input_parameters(
            resolved,
            declarations,
            qubit_role_data_sources(dict(self._stored_calibration(backend, qid))),
        )
        values: dict[str, float] = {}
        for name, declaration in declarations.items():
            value = resolved[name].value
            declaration.validate_effective_value(name, value)
            error = finite_value_error(value, name)
            if error is not None:
                raise ValueError(error)
            values[name] = float(cast("int | float | str", value))
        return _ChevronInputs(
            control_frequency=values["control_frequency"],
            readout_frequency=values["readout_frequency"],
            readout_amplitude=values["readout_amplitude"],
            control_amplitude=values["coarse_control_amplitude"],
        )

    @staticmethod
    def _stored_calibration(backend: QubexBackend, qid: str) -> Mapping[str, Any]:
        """The qubit's stored calibration values, or an empty mapping without a chip."""
        project_id = backend.config.get("project_id")
        chip_id = backend.config.get("chip_id")
        if not project_id or not chip_id:
            return {}
        from qdash.repository.qubit import MongoQubitCalibrationRepository

        return MongoQubitCalibrationRepository().get_calibration_data(
            project_id=project_id, chip_id=chip_id, qid=qid
        )

    def _measurement_units(
        self, backend: QubexBackend, qids: list[str]
    ) -> tuple[list[list[str]], dict[str, int]]:
        """Qids measured by one call, and each multiplexed qid's local MUX slot.

        With ``multiplex_qubits`` a unit is the batch's qubits of one MUX;
        otherwise, and for a standalone qubit, it is one qubit.
        """
        if not self._run_value("multiplex_qubits"):
            return [[qid] for qid in qids], {}
        mapping = backend.ensure_mux_mapping_compatible()
        units: dict[str, list[str]] = {}
        slots: dict[str, int] = {}
        for qid in qids:
            mux_id = mapping.find_mux(qid)
            if mux_id is None:
                units[f"qid:{qid}"] = [qid]
                continue
            units.setdefault(f"mux:{mux_id}", []).append(qid)
            slots[qid] = mapping.slot_of(qid)
        return list(units.values()), slots

    def _measure_units(
        self,
        exp: Any,
        units: list[list[str]],
        inputs: Mapping[str, _ChevronInputs],
        amplitudes: Mapping[str, float],
        slots: Mapping[str, int],
    ) -> dict[str, Any]:
        """One attempt for the qubits in ``amplitudes``, merged into one result."""
        merged: dict[str, Any] = {key: {} for key in (*_PER_TARGET_KEYS, "figures")}
        merged["readout_groups"] = []
        for unit in units:
            labels = [label for label in unit if label in amplitudes]
            if not labels:
                continue
            if self._run_value("multiplex_qubits"):
                result = self._run_multiplexed(exp, labels, inputs, amplitudes, slots)
                merged["readout_groups"].extend(result["readout_groups"])
            else:
                result = self._run_single(exp, labels[0], inputs[labels[0]], amplitudes[labels[0]])
                merged["readout_groups"].append(labels)
            for key in _PER_TARGET_KEYS:
                merged[key].update(result.get(key) or {})
            merged["figures"].update(result.get("figures") or {})
            merged["time_range"] = result.get("time_range")
            merged["detuning_range"] = result.get("detuning_range")
        return merged

    def _run_multiplexed(
        self,
        exp: Any,
        labels: list[str],
        inputs: Mapping[str, _ChevronInputs],
        amplitudes: Mapping[str, float],
        slots: Mapping[str, int],
    ) -> dict[str, Any]:
        """Measure one MUX's qubits with the multiplexed shim, control carriers as in ``run``."""
        with ExitStack() as stack:
            for label in labels:
                stack.enter_context(
                    self._modified_qubit_readout_frequencies(
                        exp,
                        qubit_label=label,
                        frequency_overrides={label: inputs[label].control_frequency},
                    )
                )
            return multiplexed_adaptive_chevron(
                exp,
                labels,
                frequencies={label: inputs[label].control_frequency for label in labels},
                amplitudes={label: amplitudes[label] for label in labels},
                readout_frequencies={label: inputs[label].readout_frequency for label in labels},
                readout_amplitudes={label: inputs[label].readout_amplitude for label in labels},
                mux_slots=(
                    {label: slots[label] for label in labels} if labels[0] in slots else None
                ),
                max_readout_span_ghz=float(self._run_value("max_readout_span_ghz")),
                allow_adjacent=bool(self._run_value("allow_adjacent_multiplex")),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                plot=False,
                save_image=False,
            )

    def _run_single(
        self, exp: Any, label: str, inputs: _ChevronInputs, amplitude: float
    ) -> dict[str, Any]:
        """Measure one qubit with the Qubex adaptive chevron under ``run``'s settings."""
        with (
            temporary_readout_amplitudes(exp, {label: inputs.readout_amplitude}),
            self._modified_qubit_readout_frequencies(
                exp,
                qubit_label=label,
                frequency_overrides={
                    label: inputs.control_frequency,
                    "R" + label: inputs.readout_frequency,
                },
            ),
        ):
            return self._run_adaptive_chevron(
                exp=exp,
                label=label,
                qubit_frequency=inputs.control_frequency,
                control_amplitude=amplitude,
            )

    def _log_attempt(
        self, label: str, amplitude: float, result: Mapping[str, Any], error: str | None
    ) -> None:
        run_logger(logger).info(
            f"[batch_run] CheckAdaptiveChevron attempt for {label}: "
            f"control_amplitude={amplitude:.6g}, "
            "peak_background_rms_ratio="
            f"{self._target_value(result, 'peak_background_rms_ratios', label)}, "
            f"target_amplitude={self._target_value(result, 'target_amplitudes', label)}, "
            f"{'accepted' if error is None else f'rejected ({error})'}"
        )

    def _merged_result(
        self,
        attempts: Mapping[str, list[Attempt]],
        inputs: Mapping[str, _ChevronInputs],
        input_errors: Mapping[str, str],
    ) -> dict[str, Any]:
        """Each qubit's selected attempt, merged into the payload ``postprocess`` reads."""
        merged: dict[str, Any] = {key: {} for key in (*_PER_TARGET_KEYS, "figures")}
        merged.update(
            {
                "control_amplitude_used": {},
                "attempts": {},
                "readout_amplitude_used": {},
                "input_errors": dict(input_errors),
            }
        )
        for label, label_attempts in attempts.items():
            if not label_attempts:
                continue
            amplitude, result, _ = self._select_attempt(label_attempts, label)
            for key in _PER_TARGET_KEYS:
                value = self._target_value(result, key, label)
                if value is not None:
                    merged[key][label] = value
            figures = result.get("figures") or {}
            merged["figures"].update(
                {key: figure for key, figure in figures.items() if key.startswith(f"{label}_")}
            )
            merged.setdefault("time_range", result.get("time_range"))
            merged.setdefault("detuning_range", result.get("detuning_range"))
            merged["control_amplitude_used"][label] = amplitude
            merged["readout_amplitude_used"][label] = inputs[label].readout_amplitude
            merged["attempts"][label] = [
                self._attempt_summary(attempt_amplitude, attempt_result, error, label)
                for attempt_amplitude, attempt_result, error in label_attempts
            ]
        return merged
