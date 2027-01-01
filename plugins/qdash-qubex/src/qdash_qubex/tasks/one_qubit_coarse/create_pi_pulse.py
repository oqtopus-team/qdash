from functools import cached_property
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
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.fit_quality import reports_fit_r2
from qdash_qubex.tasks._runtime.validation import finite_value_error
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)


class CreatePIPulse(QubexTask):
    """Task to create the pi pulse."""

    name: str = "CreatePIPulse"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Calibrates the amplitude of a 32 ns flat-top pi pulse by sweeping amplitude around"
            " the Rabi-model estimate over a train of repeated pulses. It writes pi_amplitude "
            "and pi_duration."
        ),
        when_to_use=(
            "Run it after CheckRabi. CheckT2Echo, CheckGEFRelaxation, and readout optimization "
            "rely on a pi pulse; CheckPIPulse verifies it."
        ),
        prerequisites=(
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # A Ramsey refines it by far less than the pulse bandwidth: the amplitudes stay good.
        params.control_frequency.required(
            fallback_parameter_names=("qubit_frequency",), invalidates_outputs=False
        ),
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam calibrates the pulse and normalizes IQ; validate its readout context.
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "pi_duration": RunParameterSpec(
            unit=Unit.ns, value_type="int", default=PI_DURATION, description="PI pulse duration"
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots for calibration",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for calibration",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_amplitude,
        params.pi_duration.with_default(None),
    )

    @override
    @reports_fit_r2
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        pi_amplitude = result.data[label].calib_value
        figures = [result.data[label].fit()["fig"]]
        validation_error = finite_value_error(
            pi_amplitude,
            f"CreatePIPulse pi_amplitude for {label}",
            minimum=0.0,
            maximum=1.0,
        )
        if validation_error is not None:
            return self.reject(validation_error, figures=figures)
        return self.accept(
            outputs={
                "pi_amplitude": pi_amplitude,
                "pi_duration": self.run_int("pi_duration"),
            },
            figures=figures,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self.inputs[params.readout_amplitude]},
            control_amplitude={label: self.inputs[params.control_amplitude]},
        ):
            result = exp.calibrate_pi_pulse(
                targets=[label],
                n_rotations=1,
                duration=self.run_int("pi_duration"),
                n_shots=self.run_int("shots"),
                shot_interval=self.run_int("interval"),
            )
        self.save_calibration(backend)
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs every batch, each qubit of a group on its own.

        Qubex's pulse calibration calibrates its targets one after another and
        updates the calibration note as it goes, so a group gains nothing from one call.
        """
        return OneQubitBatchRunner(self)
