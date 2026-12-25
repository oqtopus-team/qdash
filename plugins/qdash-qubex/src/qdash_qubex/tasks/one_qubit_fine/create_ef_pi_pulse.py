"""Calibrate the EF pi pulse."""

from typing import ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS, PI_DURATION
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
    r2_quality_metrics,
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._runtime.validation import (
    DEFAULT_RABI_R2_THRESHOLD,
    finite_value_error,
    first_validation_error,
    require_ef_configuration,
)
from qdash_qubex.tasks.base import QubexTask, readout_duration_run_parameter


class CreateEFPIPulse(QubexTask):
    """Calibrate and store a flat-top EF pi pulse."""

    name: str = "CreateEFPIPulse"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Calibrates the amplitude of a flat-top pi pulse on the e-to-f transition and "
            "writes ef_pi_amplitude and ef_pi_duration."
        ),
        when_to_use=(
            "Run it after CheckEFRabi. CheckThermalExcitation, CheckGEFRelaxation, "
            "CheckReadoutMIST, and CheckAdaptiveFHChevron require the EF pi pulse."
        ),
        prerequisites=(
            (
                "GE and EF drive targets configured in the current session: run ConfigureEF, or"
                " start with ConfigureAll, using configuration_mode ge-ef-cr or ge-ef-fh."
            ),
            "EF Rabi parameters (ef_rabi_*) stored by CheckEFRabi.",
            "control_frequency_ef (or ef_frequency) stored by CheckAdaptiveEFChevron.",
            (
                "control_frequency, control_amplitude, readout_frequency, and readout_amplitude"
                " are stored; hpi_amplitude and hpi_duration stored by CreateHPIPulse."
            ),
        ),
    )
    r2_threshold: float = DEFAULT_RABI_R2_THRESHOLD
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_frequency_ef.required(fallback_parameter_names=("ef_frequency",)),
        params.control_amplitude,
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        params.ef_rabi_amplitude.required(
            ui_group="EF Rabi normalization", ui_group_collapsed=True
        ),
        params.ef_rabi_frequency.required(
            ui_group="EF Rabi normalization", ui_group_collapsed=True
        ),
        params.ef_rabi_phase.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
        params.ef_rabi_offset.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
        params.ef_rabi_angle.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
        params.ef_rabi_noise.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
        params.ef_rabi_distance.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
        params.ef_rabi_reference_phase.required(
            ui_group="EF Rabi normalization", ui_group_collapsed=True
        ),
        params.ef_rabi_r2.required(ui_group="EF Rabi normalization", ui_group_collapsed=True),
    )
    # Kept as entries: readout_duration comes from a shared helper, and postprocess validates
    # the raw duration so an invalid value is rejected.
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "ef_pi_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=PI_DURATION,
            description="EF pi pulse duration",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Shots per EF pi calibration point",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ef_pi_amplitude,
        params.ef_pi_duration,
    )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_ef_configuration(exp, label)
        ef_label = exp.ctx.resolve_ef_label(label)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self.inputs[params.readout_amplitude]},
            control_amplitude={label: self.inputs[params.control_amplitude]},
            frequencies={
                exp.ctx.resolve_ge_label(label): self.inputs[params.control_frequency],
                ef_label: self.inputs[params.control_frequency_ef],
                exp.ctx.resolve_read_label(label): self.inputs[params.readout_frequency],
            },
        ):
            result = exp.calibrate_ef_pi_pulse(
                targets=label,
                duration=self.run_parameters["ef_pi_duration"].get_value(),
                r2_threshold=self.r2_threshold,
                n_shots=self.run_int("shots"),
                shot_interval=self.run_float("interval"),
                plot=False,
            )
        if not self.r2_is_lower_than_threshold(result.data[ef_label].r2):
            self.save_calibration(backend)
        return RunResult(raw_result=result)

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        ef_label = exp.ctx.resolve_ef_label(self.get_qubit_label(backend, qid))
        data = run_result.raw_result.data[ef_label]
        amplitude = float(data.calib_value)
        duration = float(self.run_parameters["ef_pi_duration"].get_value())
        r2 = data.r2
        r2_error = finite_value_error(r2, f"EF pi R² for {ef_label}", maximum=1.0)
        if r2_error is None and self.r2_is_lower_than_threshold(r2):
            r2_error = f"EF pi R² must exceed {self.r2_threshold}: {r2}"
        figures = [data.fit()["fig"]]
        quality_metrics = r2_quality_metrics(r2)
        validation_error = first_validation_error(
            r2_error,
            finite_value_error(amplitude, f"EF pi amplitude for {ef_label}", minimum=0, maximum=1),
            finite_value_error(duration, f"EF pi duration for {ef_label}", minimum=0),
        )
        if validation_error is not None:
            return self.reject(validation_error, figures=figures, quality_metrics=quality_metrics)
        return self.accept(
            outputs={"ef_pi_amplitude": amplitude, "ef_pi_duration": duration},
            figures=figures,
            quality_metrics=quality_metrics,
        )
