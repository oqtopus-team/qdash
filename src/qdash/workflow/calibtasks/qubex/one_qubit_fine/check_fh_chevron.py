"""Measure the FH transition with a fixed chevron sweep."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

from qubex.contrib.experiment import estimate_fh_frequency_from_chevron
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL, DEFAULT_SHOTS
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._runtime.validation import (
    finite_value_error,
    first_validation_error,
    require_fh_configuration,
)
from qdash.workflow.calibtasks.qubex.base import QubexTask, readout_duration_run_parameter
from qdash.workflow.calibtasks.qubex.one_qubit_fine.efh_chevron import (
    fit_fh_harmonics,
    fixed_chevron_inputs,
    fixed_sweep_frequency_error,
    measured_frequency,
    order_chevron_figures,
    resolve_fh_seed_frequency,
    restore_fh_harmonic_fit_limit,
    run_fixed_chevron_sweep,
    validate_fixed_chevron_snapshot,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.backends.qubex import QubexBackend


class CheckFHChevron(QubexTask):
    """Measure the FH resonance in a fixed detuning and duration range."""

    name: str = "CheckFHChevron"
    task_type: str = "qubit"
    persist_calibration_note: ClassVar[bool] = False
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures the FH resonance with one fixed chevron sweep and estimates "
            "EC, EJ1, and EJ2 when the fit meets the residual limit."
        ),
        when_to_use=(
            "Use when the sweep center and drive amplitude are known. Turn off Update "
            "calibration values in the Task Workbench to keep the measurement in task history."
        ),
        prerequisites=(
            "Configure GE, EF, and FH targets in the current session using ge-ef-fh.",
            "CreateHPIPulse and CreateEFPIPulse have stored the preparation pulse calibrations.",
            "CheckEFChevron or CheckAdaptiveEFChevron has measured the EF frequency.",
            "The GE drive amplitude and frequency and the readout amplitude and frequency are stored.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_frequency_ef.required(fallback_parameter_names=("ef_frequency",)),
        params.qubit_frequency.optional(user_override="forbidden").with_description(
            "Measured GE resonance preferred for the harmonic fit"
        ),
        params.ef_frequency.optional(user_override="forbidden").with_description(
            "Measured EF resonance preferred for the harmonic fit"
        ),
        params.control_amplitude.with_description(
            "Calibrated GE amplitude used to derive the FH drive amplitude"
        ),
        params.hpi_amplitude,
        params.hpi_duration,
        params.ef_pi_amplitude,
        params.ef_pi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "center_frequency": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=None,
            description=(
                "FH sweep center. Defaults to the configured FH frequency or "
                "twice the EF drive frequency minus the GE drive frequency."
            ),
        ),
        "drive_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description="Normalized FH drive amplitude. Defaults to GE amplitude divided by sqrt(3).",
        ),
        "detuning_range": RunParameterSpec(
            unit=Unit.GHz,
            value_type="np.linspace",
            default=(-0.05, 0.05, 41),
            description="FH detuning sweep relative to center_frequency",
        ),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="range",
            default=(0, 257, 8),
            description="FH drive duration sweep",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS // 4,
            description="Number of shots per FH chevron point",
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
            default=5.0,
            description="Minimum matched-transform peak/background RMS ratio",
        ),
        "maximum_harmonic_fit_residual": RunParameterSpec(
            unit=Unit.GHz,
            value_type="float",
            default=0.005,
            description="Maximum absolute GE, EF, or FH residual for publishing EC, EJ1, and EJ2",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.fh_frequency.publish("fh_frequency", "control_frequency_fh"),
        params.charging_energy.with_default(None),
        params.josephson_energy_first_harmonic.with_default(None),
        params.josephson_energy_second_harmonic.with_default(None),
    )

    @override
    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        validate_fixed_chevron_snapshot(self.name, parameters)

    @override
    def prepare_run(self, backend: QubexBackend, qid: str) -> None:
        """Leave the session untouched; ``run`` applies and restores pulse inputs in place."""

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        """Restore the harmonic fit limit when replaying an older parameter snapshot."""
        super().resolve_run_parameters(backend, qid)
        restore_fh_harmonic_fit_limit(self)

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = exp.ctx.resolve_fh_label(self.get_qubit_label(backend, qid))
        result = run_result.raw_result
        frequency = result.data["resonant_frequencies"].get(label)
        ef_frequency = measured_frequency(self.input_parameters, "ef_frequency")
        if ef_frequency is None:
            ef_frequency = self._get_calibration_value("control_frequency_ef")
        threshold = self.run_parameters["minimum_peak_background_rms_ratio"].get_value()
        threshold_error = finite_value_error(
            threshold, "minimum_peak_background_rms_ratio", minimum=0
        )
        frequency_error = finite_value_error(
            frequency, "fh_frequency", minimum=0, maximum=ef_frequency
        )
        if frequency_error is None and float(frequency) == 0:
            frequency_error = "fh_frequency must be positive"
        validation_error = first_validation_error(
            frequency_error,
            fixed_sweep_frequency_error(result, label, frequency),
            threshold_error,
            finite_value_error(
                result.data["peak_background_rms_ratios"].get(label),
                "FH chevron peak/background RMS ratio",
                minimum=threshold if threshold_error is None else None,
            ),
        )
        self.output_parameters["fh_frequency"].value = frequency
        declared_outputs = self.attach_execution_id(execution_id)
        output_parameters = {"fh_frequency": declared_outputs["fh_frequency"]}
        if validation_error is None:
            fit = fit_fh_harmonics(self, qid, float(frequency))
            if fit is not None:
                for name, energy in (
                    ("charging_energy", fit.ec),
                    ("josephson_energy_first_harmonic", fit.ej1),
                    ("josephson_energy_second_harmonic", fit.ej2),
                ):
                    output_parameters[name] = declared_outputs[name].model_copy(
                        update={"value": energy}
                    )
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=order_chevron_figures(result, label),
            validation_error=validation_error,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_fh_configuration(exp, label)
        control_amplitude = self._get_calibration_value("control_amplitude")
        ge_frequency = self._get_calibration_value("control_frequency")
        ef_frequency = self._get_calibration_value("control_frequency_ef")
        fh_frequency = resolve_fh_seed_frequency(exp, label, ge_frequency, ef_frequency)
        ef_label = exp.ctx.resolve_ef_label(label)
        with (
            fixed_chevron_inputs(self, backend, qid, label, control_amplitude, ef_label=ef_label),
            exp.modified_frequencies(
                {
                    exp.ctx.resolve_ge_label(label): ge_frequency,
                    ef_label: ef_frequency,
                    exp.ctx.resolve_read_label(label): self._get_calibration_value(
                        "readout_frequency"
                    ),
                }
            ),
        ):
            result = run_fixed_chevron_sweep(
                self,
                estimate_fh_frequency_from_chevron,
                exp,
                label,
                fh_frequency,
                control_amplitude / math.sqrt(3),
            )
        return RunResult(raw_result=result)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        raise NotImplementedError(f"{self.name} does not support batch execution")
