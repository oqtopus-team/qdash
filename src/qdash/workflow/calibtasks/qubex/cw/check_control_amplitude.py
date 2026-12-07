import copy
import logging
from typing import TYPE_CHECKING, Any, ClassVar, cast

import numpy as np
from qubex.experiment.experiment_constants import DEFAULT_RABI_FREQUENCY
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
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
from qdash.workflow.calibtasks.quality_warnings import FLOAT_TOLERANCE, frequency_edge_warning
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.logging_config import run_logger

if TYPE_CHECKING:
    import plotly.graph_objs as go

logger = logging.getLogger(__name__)

MAX_COARSE_CONTROL_AMPLITUDE = 1.0
# A coarse control amplitude at or above this is at the drive ceiling.
SATURATED_CONTROL_AMPLITUDE = 0.99


class CheckControlAmplitude(QubexTask):
    """Task to estimate the control amplitude.

    Sweeps the drive frequency around the operational control frequency
    (``control_frequency`` ± ``frequency_span``) using the dedicated 1024 ns
    Qubex spectroscopy readout pulse and fits a sqrt-Lorentzian
    to scale the drive amplitude so that the resulting Rabi rate matches
    ``target_rabi_rate``.
    """

    name: str = "CheckControlAmplitude"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the drive frequency over ±150 MHz around control_frequency and fits the "
            "phase response to a square-root Lorentzian whose width gives the Rabi rate. It "
            "rescales the drive amplitude to the target Rabi rate (12.5 MHz by default) and "
            "refines coarse_qubit_frequency and coarse_control_amplitude."
        ),
        when_to_use=(
            "Run it after CheckQubitSpectroscopy to improve the amplitude and frequency seeds "
            "for CheckAdaptiveChevron. The values remain coarse and are not calibrated "
            "control_amplitude or qubit_frequency."
        ),
        prerequisites=(
            (
                "control_frequency (or coarse_qubit_frequency), readout_frequency (or "
                "resonator_frequency), readout_amplitude, and coarse_control_amplitude are "
                "stored, normally by CheckQubitSpectroscopy."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # Coarse f01 from CheckQubitSpectroscopy (5 MHz grid). The sqrt-Lorentzian
        # fit refines this to sub-MHz precision. New workflows pass it through
        # control_frequency; coarse_qubit_frequency remains a legacy fallback.
        params.control_frequency.required(fallback_parameter_names=("coarse_qubit_frequency",)),
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.readout_amplitude,
        # Seed drive amplitude. Comes from CheckQubitSpectroscopy and is the
        # threshold amplitude where f01 first appears in the spectroscopy heatmap
        # — NOT a Rabi-rate-derived control_amplitude.
        params.coarse_control_amplitude,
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
        "frequency_span": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.15,
            description="Half-span around control_frequency for the sweep (±span, default ±150 MHz)",
        ),
        "frequency_step": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.0025,
            description="Frequency step (default 2.5 MHz, ~120 points over ±150 MHz)",
        ),
        "target_rabi_rate": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=DEFAULT_RABI_FREQUENCY,
            description="Target Rabi rate used to scale the estimated control amplitude",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=8192,
            description=(
                "Number of shots per frequency point. Higher than the usual "
                "CALIBRATION_SHOTS (2048) because this is a 1D scan and the "
                "phase response can still be small near the spectroscopy-derived "
                "seed amplitude — extra averaging is needed to get the signal "
                "above the noise floor for a stable sqrt-Lorentzian fit."
            ),
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Shot interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.coarse_control_amplitude.with_description(
            "Refined coarse drive-amplitude seed for downstream chevron tasks. "
            "Still a coarse calibration value, but improved over the spectroscopy seed "
            "and capped at 1.0 a.u."
        ),
        params.coarse_qubit_frequency.publish(
            "coarse_qubit_frequency", "control_frequency"
        ).with_description(
            "Refined f01 estimate from the bounded sqrt-Lorentzian fit "
            "(better than the spectroscopy 5 MHz grid, but still NOT a "
            "calibrated qubit_frequency — that comes from CheckAdaptiveChevron's "
            "Rabi-detuning fit)."
        ),
    )

    def _build_frequency_range(self, qubit_frequency: float) -> Any:
        span = float(self.run_parameters["frequency_span"].get_value())
        step = float(self.run_parameters["frequency_step"].get_value())
        return np.arange(qubit_frequency - span, qubit_frequency + span, step)

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result[label]

        estimated_amplitude = result.get("estimated_amplitude")
        rabi_rate = result.get("rabi_rate")
        f0 = result.get("f0")
        r2 = result.get("r2")
        fig = cast("go.Figure | None", result.get("fig"))

        figures: list[go.Figure] = []
        if fig is not None:
            figures.append(fig)

        output_params_copy = copy.deepcopy(self.output_parameters)
        coarse_input_param = self.input_parameters["coarse_control_amplitude"]
        coarse_floor = (
            float(coarse_input_param.value) if coarse_input_param.value is not None else None
        )
        control_frequency_param = self.input_parameters["control_frequency"]
        coarse_frequency = (
            float(control_frequency_param.value)
            if control_frequency_param.value is not None
            else None
        )
        if estimated_amplitude is not None:
            calibrated_amplitude = float(estimated_amplitude)
            if coarse_floor is not None and calibrated_amplitude < coarse_floor:
                run_logger(logger).info(
                    f"Estimated control amplitude for qid={qid} was below "
                    f"coarse_control_amplitude; using floor {coarse_floor:.6f} a.u. "
                    f"instead of {calibrated_amplitude:.6f} a.u."
                )
                calibrated_amplitude = coarse_floor
            if calibrated_amplitude > MAX_COARSE_CONTROL_AMPLITUDE:
                run_logger(logger).info(
                    f"Estimated coarse control amplitude for qid={qid} exceeded "
                    f"{MAX_COARSE_CONTROL_AMPLITUDE:.1f} a.u.; using cap instead of "
                    f"{calibrated_amplitude:.6f} a.u."
                )
                calibrated_amplitude = MAX_COARSE_CONTROL_AMPLITUDE
            output_params_copy["coarse_control_amplitude"].value = calibrated_amplitude
            rabi_rate_msg = (
                f", rabi_rate={float(rabi_rate) * 1e3:.3f} MHz" if rabi_rate is not None else ""
            )
            run_logger(logger).info(
                f"Estimated coarse control amplitude for qid={qid}: "
                f"{calibrated_amplitude:.6f} a.u.{rabi_rate_msg}"
            )
        else:
            run_logger(logger).warning(
                f"Failed to estimate control amplitude for qid={qid}: "
                "sqrt-Lorentzian fit did not converge; propagating spectroscopy coarse values"
            )
            if coarse_floor is not None:
                output_params_copy["coarse_control_amplitude"].value = min(
                    coarse_floor, MAX_COARSE_CONTROL_AMPLITUDE
                )
            if coarse_frequency is not None:
                output_params_copy["coarse_qubit_frequency"].value = coarse_frequency

        # Refine coarse_qubit_frequency from the bounded sqrt-Lorentzian fit center.
        # The fit's f0 is constrained to [sweep_min, sweep_max] (see
        # qubex/analysis/fitting.py:1318-1322), so we never extrapolate outside
        # the sweep — unlike fit_detuned_rabi.
        if f0 is not None:
            output_params_copy["coarse_qubit_frequency"].value = float(f0)
            r2_msg = f", R²={float(r2):.3f}" if r2 is not None else ""
            run_logger(logger).info(
                f"Refined coarse_qubit_frequency for qid={qid}: {float(f0):.6f} GHz{r2_msg}"
            )

        for value in output_params_copy.values():
            value.execution_id = execution_id

        amplitude = output_params_copy["coarse_control_amplitude"].value
        return PostProcessResult(
            output_parameters=output_params_copy,
            figures=figures,
            warnings=self._quality_warnings(
                None if amplitude is None else float(amplitude),
                None if f0 is None else float(f0),
                coarse_frequency,
            ),
        )

    def _quality_warnings(
        self,
        amplitude: float | None,
        fitted_frequency: float | None,
        control_frequency: float | None,
    ) -> list[TaskWarning]:
        """Borderline signals on an accepted result: a saturated drive, or a fit at the sweep edge."""
        warnings: list[TaskWarning] = []
        if amplitude is not None and amplitude >= SATURATED_CONTROL_AMPLITUDE - FLOAT_TOLERANCE:
            warnings.append(
                TaskWarning(
                    code="amplitude_saturated",
                    message=(
                        f"coarse_control_amplitude={amplitude:.6g} "
                        f"(>= {SATURATED_CONTROL_AMPLITUDE})"
                    ),
                )
            )
        if fitted_frequency is not None and control_frequency is not None:
            sweep = self._build_frequency_range(control_frequency)
            if len(sweep) > 0:
                edge = frequency_edge_warning(
                    fitted_frequency, float(sweep[0]), float(sweep[-1]), range_name="sweep"
                )
                if edge is not None:
                    warnings.append(edge)
        return warnings

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        resonator_label = self.get_resonator_label(backend, qid)

        control_frequency_param = self.input_parameters["control_frequency"]
        readout_freq_param = self.input_parameters["readout_frequency"]
        seed_amp_param = self.input_parameters["coarse_control_amplitude"]
        if control_frequency_param is None or control_frequency_param.value is None:
            raise ValueError("control_frequency input parameter is required")
        if readout_freq_param is None or readout_freq_param.value is None:
            raise ValueError("readout_frequency input parameter is required")
        if seed_amp_param is None or seed_amp_param.value is None:
            raise ValueError("coarse_control_amplitude input parameter is required")

        control_frequency = float(control_frequency_param.value)
        readout_frequency = float(readout_freq_param.value)
        readout_amplitude = self._get_readout_amplitude_value()
        coarse_control_amplitude = float(seed_amp_param.value)
        frequency_range = self._build_frequency_range(control_frequency)

        run_logger(logger).info(
            f"[run] CheckControlAmplitude params for {label}: "
            f"control_frequency={control_frequency:.6f} GHz, "
            f"sweep=[{frequency_range[0]:.6f}, {frequency_range[-1]:.6f}] GHz "
            f"({len(frequency_range)} points), "
            f"coarse_control_amplitude={coarse_control_amplitude:.6f}, "
            f"readout_frequency={readout_frequency:.6f} GHz, "
            f"readout_amplitude={readout_amplitude:.6f}"
        )

        # `measure_qubit_resonance` does not accept readout_frequency, so we
        # apply it via the modified_frequencies context manager.
        # Note: we use measure_qubit_resonance (not the deprecated
        # estimate_control_amplitude) because it applies np.unwrap to the
        # phases before fitting — the deprecated version fits raw phases that
        # wrap at ±π near resonance, which makes fit_sqrt_lorentzian unstable
        # (e.g. R²≈0 with nonsensical Omega).
        with self._modified_qubit_readout_frequencies(
            exp,
            qubit_label=label,
            resonator_label=resonator_label,
            frequency_overrides={label: control_frequency, resonator_label: readout_frequency},
        ):
            result = exp.measure_qubit_resonance(
                label,
                simultaneous_drive=self.run_parameters["simultaneous_drive"].get_value(),
                frequency_range=frequency_range,
                control_amplitude=coarse_control_amplitude,
                readout_amplitude=readout_amplitude,
                target_rabi_rate=float(self.run_parameters["target_rabi_rate"].get_value()),
                n_shots=int(self.run_parameters["shots"].get_value()),
                shot_interval=float(self.run_parameters["interval"].get_value()),
            )

        self.save_calibration(backend)
        return RunResult(raw_result={label: result})
