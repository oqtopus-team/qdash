from functools import cached_property
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import override

if TYPE_CHECKING:
    import plotly.graph_objs as go
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS, DRAG_PI_DURATION
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL

from qdash.plugin_sdk import (
    InputParameterModel,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    ProgressPlan,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
    per_qubit_postprocess,
)
from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    first_validation_error,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)


class CreateDRAGPIPulse(QubexTask):
    """Task to create the DRAG pi pulse."""

    name: str = "CreateDRAGPIPulse"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Calibrates a 24 ns DRAG pi pulse: two iterations of amplitude calibration and a "
            "DRAG beta sweep over repeated X180 and -X180 pairs. It writes drag_pi_amplitude, "
            "drag_pi_beta, and drag_pi_duration."
        ),
        when_to_use=(
            "Run it after CheckRabi. CreateZX90 and the other cross-resonance tasks use it as "
            "the control-qubit echo pulse, and Qubex prefers it for state preparation."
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
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam calibrates the pulse and normalizes IQ; validate its readout context.
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "drag_pi_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DRAG_PI_DURATION,
            description="PI pulse duration",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.drag_pi_beta,
        params.drag_pi_amplitude,
        params.drag_pi_duration.with_default(None),
    )

    def get_progress_plan(self) -> ProgressPlan:
        """Return the progress range emitted by Qubex DRAG pi calibration."""
        return ProgressPlan(4, 4)

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        self.output_parameters["drag_pi_beta"].value = result["beta"][label]
        self.output_parameters["drag_pi_amplitude"].value = result["amplitude"][label]["amplitude"]
        self.output_parameters["drag_pi_duration"].value = self.run_parameters[
            "drag_pi_duration"
        ].get_value()
        output_parameters = self.attach_execution_id(execution_id)
        figures: list[go.Figure] = [result["amplitude"][label]["fig"]]
        validation_error = first_validation_error(
            finite_value_error(
                self.output_parameters["drag_pi_beta"].value,
                f"CreateDRAGPIPulse drag_pi_beta for {label}",
            ),
            finite_value_error(
                self.output_parameters["drag_pi_amplitude"].value,
                f"CreateDRAGPIPulse drag_pi_amplitude for {label}",
                minimum=0.0,
                maximum=1.0,
            ),
        )
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        labels = [exp.get_qubit_label(int(qid))]
        readout_amp_param = self.input_parameters["readout_amplitude"]
        exp.params.readout_amplitude[labels[0]] = readout_amp_param.value
        control_amp_param = self.input_parameters["control_amplitude"]
        exp.params.control_amplitude[labels[0]] = control_amp_param.value
        self._restore_rabi_context(backend, qid)
        result = exp.calibrate_drag_pi_pulse(
            targets=labels,
            n_rotations=4,
            n_turns=1,
            n_iterations=2,
            duration=self.run_parameters["drag_pi_duration"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        self.save_calibration(backend)
        r2 = result["amplitude"][exp.get_qubit_label(int(qid))]["r2"]
        return RunResult(raw_result=result, r2={qid: r2})

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, each qubit of a group on its own.

        Qubex's pulse calibration calibrates its targets one after another and
        updates the calibration note as it goes, so a group gains nothing from one call.
        """
        return OneQubitBatchRunner(self)

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        self.batch_runner.prepare_inputs(backend, qid)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        return self.batch_runner.prepared_inputs(qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        super().resolve_run_parameters(backend, qid)
        self.batch_runner.record_run_parameters(qid)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self.batch_runner.run(backend, qids)

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        raw = self.batch_runner.raw_data(run_result, qids)
        return super().extract_batch_raw_data(backend, run_result, qids) if raw is None else raw
