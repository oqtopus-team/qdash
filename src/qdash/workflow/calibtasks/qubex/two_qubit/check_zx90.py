from typing import ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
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


class CheckZX90(QubexTask):
    """Task to check ZX90 pulse."""

    name: str = "CheckZX90"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Applies the stored ZX90 gate repeatedly (20 times by default) and plots the target"
            " response. It writes no calibration values."
        ),
        when_to_use=(
            "Run it after CreateZX90 to see accumulated rotation error; templates run it again "
            "with more shots as a fine check."
        ),
        prerequisites=(
            (
                "The coupling qid is control-target; control-qubit and target-qubit inputs are "
                "read from each qubit's stored calibration."
            ),
            (
                "DRAG half-pi pulses (CreateDRAGHPIPulse) on both qubits and a DRAG pi pulse "
                "(CreateDRAGPIPulse) on the control qubit."
            ),
            (
                "CR and ZX90 parameters (cr_*, cancel_*, rotary_amplitude, zx_rotation_rate, "
                "zx90_gate_time) stored by CreateZX90 for the pair."
            ),
        ),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "repetitions": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=20,
            description="Number of repetitions for the PI pulse",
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

    # Input parameters from control and target qubits
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        # Control/target RabiParams normalize IQ; validate both readout contexts.
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
        # Control qubit parameters
        "control_qubit_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="control_frequency",
            fallback_parameter_names=("qubit_frequency",),
            qid_role="control",
            unit=Unit.GHz,
        ),
        "control_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="control",
            unit=Unit.ns,
        ),
        "control_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_drag_pi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_pi_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_drag_pi_duration": InputParameterSpec.required_database(
            parameter_name="drag_pi_duration",
            parameter_aliases=("drag_pi_length",),
            qid_role="control",
            unit=Unit.ns,
        ),
        "control_drag_pi_beta": InputParameterSpec.required_database(
            parameter_name="drag_pi_beta",
            qid_role="control",
            unit=Unit.au,
        ),
        "control_readout_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_frequency",
            fallback_parameter_names=("resonator_frequency",),
            qid_role="control",
            unit=Unit.GHz,
        ),
        "control_readout_amplitude": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        # Target qubit parameters
        "target_qubit_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="control_frequency",
            fallback_parameter_names=("qubit_frequency",),
            qid_role="target",
            unit=Unit.GHz,
        ),
        "target_readout_frequency": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_frequency",
            fallback_parameter_names=("resonator_frequency",),
            qid_role="target",
            unit=Unit.GHz,
        ),
        "target_readout_amplitude": InputParameterSpec.database_or_default(
            default=0,
            parameter_name="readout_amplitude",
            qid_role="target",
            unit=Unit.au,
        ),
        # CR parameters (from previous calibration)
        "cr_duration": InputParameterSpec.required_database(
            parameter_name="cr_duration", qid_role="coupling", unit=Unit.ns
        ),
        "cr_amplitude": InputParameterSpec.required_database(
            parameter_name="cr_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        "cr_phase": InputParameterSpec.required_database(
            parameter_name="cr_phase",
            qid_role="control",
            unit=Unit.au,
        ),
        "cr_beta": InputParameterSpec.required_database(
            parameter_name="cr_beta", qid_role="control", unit=Unit.au
        ),
        "cancel_amplitude": InputParameterSpec.required_database(
            parameter_name="cancel_amplitude",
            qid_role="target",
            unit=Unit.au,
        ),
        "cancel_phase": InputParameterSpec.required_database(
            parameter_name="cancel_phase",
            qid_role="target",
            unit=Unit.au,
        ),
        "cancel_beta": InputParameterSpec.required_database(
            parameter_name="cancel_beta",
            qid_role="target",
            unit=Unit.au,
        ),
        "rotary_amplitude": InputParameterSpec.required_database(
            parameter_name="rotary_amplitude",
            qid_role="control",
            unit=Unit.au,
        ),
        "zx_rotation_rate": InputParameterSpec.required_database(
            parameter_name="zx_rotation_rate",
            qid_role="coupling",
            unit=Unit.au,
        ),
        "cr_ramptime": InputParameterSpec.required_database(
            parameter_name="cr_ramptime", qid_role="coupling", unit=Unit.ns
        ),
        "zx90_gate_time": InputParameterSpec.required_database(
            parameter_name="zx90_gate_time", qid_role="coupling", unit=Unit.ns
        ),
    }

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        control, target = (
            exp.get_qubit_label(int(q)) for q in qid.split("-")
        )  # e.g., "0-1" → "Q00","Q01"
        result = run_result.raw_result
        figures = [
            result.data[control].plot(normalize=True, return_figure=True),
            result.data[target].plot(normalize=True, return_figure=True),
        ]
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=figures
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        control, target = (
            exp.get_qubit_label(int(q)) for q in qid.split("-")
        )  # e.g., "0-1" → "Q00","Q01"
        x180 = {control: exp.drag_pi_pulse[control]}
        zx90_pulse = exp.zx90(control, target, x180=x180, **self._resolved_zx90_kwargs())
        result = exp.repeat_sequence(
            sequence=zx90_pulse,
            repetitions=self.run_parameters["repetitions"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)
