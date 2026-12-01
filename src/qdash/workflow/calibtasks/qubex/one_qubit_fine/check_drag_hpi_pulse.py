from typing import ClassVar

from qubex.experiment.experiment_constants import DEFAULT_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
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
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash.workflow.engine.backend.qubex import QubexBackend


class CheckDRAGHPIPulse(QubexTask):
    """Task to check the DRAG HPI pulse."""

    name: str = "CheckDRAGHPIPulse"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Applies the stored DRAG half-pi pulse repeatedly (20 times by default) and plots "
            "the normalized signal. It writes no calibration values."
        ),
        when_to_use=(
            "Run it after CreateDRAGHPIPulse to see accumulated amplitude or phase error before"
            " benchmarking."
        ),
        prerequisites=(
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            (
                "drag_hpi_amplitude, drag_hpi_duration, and drag_hpi_beta stored by "
                "CreateDRAGHPIPulse."
            ),
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
        "control_frequency": InputParameterSpec.required_database(
            fallback_parameter_names=("qubit_frequency",)
        ),
        "drag_hpi_amplitude": InputParameterSpec.required_database(),
        "drag_hpi_duration": InputParameterSpec.required_database(
            parameter_aliases=("drag_hpi_length",)
        ),
        "drag_hpi_beta": InputParameterSpec.required_database(),
        "readout_amplitude": InputParameterSpec.required_database(),
        "readout_frequency": InputParameterSpec.required_database(
            fallback_parameter_names=("resonator_frequency",)
        ),
    }
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots for pulse verification",
        ),
        "repetitions": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=20,
            description="Number of repetitions for the PI pulse",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        figures = [result.data[label].plot(normalize=True, return_figure=True)]
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=figures
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        labels = [exp.get_qubit_label(int(qid))]
        readout_amp_param = self.input_parameters["readout_amplitude"]
        exp.params.readout_amplitude[labels[0]] = readout_amp_param.value
        drag_hpi_pulse = {qubit: exp.drag_hpi_pulse[qubit] for qubit in labels}
        result = exp.repeat_sequence(
            sequence=drag_hpi_pulse,
            repetitions=self.run_parameters["repetitions"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)
