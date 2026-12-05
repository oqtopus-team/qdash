import logging
from collections.abc import Mapping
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
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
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
            "control_amplitude."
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
        peak_background_rms_ratio = self._target_value(result, "peak_background_rms_ratios", label)
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].value

        frequency_value_error = finite_value_error(
            resonant_frequency,
            f"CheckAdaptiveChevron qubit frequency for {label}",
        )
        frequency_error = finite_value_error(
            resonant_frequency,
            f"CheckAdaptiveChevron qubit frequency for {label}",
            minimum=2.5,
        )
        target_amplitude_error = self._amplitude_error(
            target_amplitude, f"CheckAdaptiveChevron target control amplitude for {label}"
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
        validation_error = first_validation_error(
            frequency_error,
            threshold_error,
            ratio_error,
            target_amplitude_error,
        )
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

        exp.params.readout_amplitude[label] = readout_amp
        with self._modified_qubit_readout_frequencies(
            exp,
            qubit_label=label,
            frequency_overrides={label: control_freq, "R" + label: readout_freq},
        ):
            result = self._run_adaptive_chevron(
                exp=exp,
                label=label,
                qubit_frequency=control_freq,
                control_amplitude=ctrl_amp_value,
            )

        self.save_calibration(backend)
        result["readout_amplitude_used"] = readout_amp
        return RunResult(raw_result=result)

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
            plot=False,
            save_image=False,
        )
        result_data = self._adaptive_result_data(adaptive_result)
        result_data["figures"] = getattr(adaptive_result, "figures", {})
        return result_data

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
            ordered_keys = preferred_keys + [
                key for key in figures_map if isinstance(key, str) and key not in preferred_keys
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
        raise NotImplementedError(f"{self.name} does not support batch execution")
