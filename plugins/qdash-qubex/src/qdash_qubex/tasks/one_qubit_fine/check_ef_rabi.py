"""Measure and persist EF Rabi parameters."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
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
from qdash_qubex.tasks._runtime.validation import (
    DEFAULT_RABI_R2_THRESHOLD,
    finite_value_error,
    first_validation_error,
    require_ef_configuration,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend


class CheckEFRabi(QubexTask):
    """Measure the EF Rabi oscillation using the Qubex session's GE pulses."""

    name: str = "CheckEFRabi"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Prepares the excited state and measures a Rabi oscillation on the e-to-f "
            "transition, storing EF Rabi parameters (ef_rabi_*) that EF pulse calibration uses "
            "for normalization."
        ),
        when_to_use=(
            "Run it after CheckAdaptiveEFChevron. Qubex prepares the excited state with its "
            "x180, which prefers a stored DRAG pi, then pi, then DRAG half-pi pulse over the "
            "recorded half-pi pulse."
        ),
        prerequisites=(
            (
                "GE and EF drive targets configured in the current session: run ConfigureEF, or"
                " start with ConfigureAll, using configuration_mode ge-ef-cr or ge-ef-fh."
            ),
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            "control_frequency_ef (or ef_frequency) stored by CheckAdaptiveEFChevron.",
            "hpi_amplitude and hpi_duration stored by CreateHPIPulse.",
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    r2_threshold: float = DEFAULT_RABI_R2_THRESHOLD

    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_frequency_ef.required(fallback_parameter_names=("ef_frequency",)),
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="range",
            default=(0, 401, 8),
            description="EF Rabi drive-time sweep",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Shots per EF Rabi point",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.ef_rabi_amplitude,
        params.ef_rabi_frequency,
        params.ef_rabi_phase,
        params.ef_rabi_offset,
        params.ef_rabi_angle,
        params.ef_rabi_noise,
        params.ef_rabi_distance,
        params.ef_rabi_reference_phase,
        params.ef_rabi_r2,
    )

    def _validation_error(self, rabi_param: object, label: str) -> str | None:
        values = {
            name: getattr(rabi_param, name)
            for name in (
                "amplitude",
                "frequency",
                "phase",
                "offset",
                "angle",
                "noise",
                "distance",
                "reference_phase",
                "r2",
            )
        }
        error = first_validation_error(
            *(
                finite_value_error(value, f"EF Rabi {name} for {label}")
                for name, value in values.items()
            )
        )
        if error is not None:
            return error
        if float(values["frequency"]) <= 0:
            return f"EF Rabi frequency must be positive for {label}: {values['frequency']}"
        if self.r2_is_lower_than_threshold(float(values["r2"])):
            return f"EF Rabi R² must exceed {self.r2_threshold} for {label}: {values['r2']}"
        return None

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_ef_configuration(exp, label)
        ef_label = exp.ctx.resolve_ef_label(label)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self._get_calibration_value("readout_amplitude")},
            control_amplitude={label: self._get_calibration_value("control_amplitude")},
            frequencies={
                exp.ctx.resolve_ge_label(label): self._get_calibration_value("control_frequency"),
                ef_label: self._get_calibration_value("control_frequency_ef"),
                exp.ctx.resolve_read_label(label): self._get_calibration_value("readout_frequency"),
            },
        ):
            # TODO(qubex): expose explicit GE preparation waveforms through
            # obtain_ef_rabi_params() and ef_rabi_experiment(). The current API
            # prepares |e> with x180(), which prefers stored DRAG PI, PI, then
            # DRAG HPI over the HPI restored from this task's recorded inputs.
            # Once supported, pass a FlatTop built from hpi_amplitude,
            # hpi_duration, and HPI_RAMPTIME, repeated twice. Do not clear note
            # entries or patch x180(): those mutate shared session state.
            result = exp.obtain_ef_rabi_params(
                targets=label,
                time_range=self.run_parameters["time_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                plot=False,
            )
        if self._validation_error(result.rabi_params[ef_label], ef_label) is None:
            self.save_calibration(backend)
        return RunResult(raw_result=result)

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        ef_label = exp.ctx.resolve_ef_label(self.get_qubit_label(backend, qid))
        result = run_result.raw_result
        param = result.rabi_params[ef_label]
        figures = [result.data[ef_label].fit()["fig"]]
        quality_metrics = r2_quality_metrics(param.r2)
        validation_error = self._validation_error(param, ef_label)
        if validation_error is not None:
            return self.reject(validation_error, figures=figures, quality_metrics=quality_metrics)
        values = {
            "ef_rabi_amplitude": param.amplitude,
            "ef_rabi_frequency": 1000.0 * param.frequency,
            "ef_rabi_phase": param.phase,
            "ef_rabi_offset": param.offset,
            "ef_rabi_angle": param.angle,
            "ef_rabi_noise": param.noise,
            "ef_rabi_distance": param.distance,
            "ef_rabi_reference_phase": param.reference_phase,
            "ef_rabi_r2": param.r2,
        }
        return self.accept(
            outputs={name: float(value) for name, value in values.items()},
            figures=figures,
            quality_metrics=quality_metrics,
        )
