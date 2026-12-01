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


class ZX90InterleavedRandomizedBenchmarking(QubexTask):
    """Task to perform ZX90 interleaved randomized benchmarking."""

    name: str = "ZX90InterleavedRandomizedBenchmarking"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Interleaves the calibrated echoed-CR ZX90 gate between random two-qubit Cliffords "
            "and writes zx90_gate_fidelity and zx90_depolarizing_rate for the pair."
        ),
        when_to_use="Run it after CreateZX90 and CheckZX90 to benchmark the two-qubit gate.",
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
        "n_trials": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=10,
            description="Number of trials",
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
        "target_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="target",
            unit=Unit.au,
        ),
        "target_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="target",
            unit=Unit.ns,
        ),
        "target_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="target",
            unit=Unit.au,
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

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {
        "zx90_gate_fidelity": OutputParameterSpec(
            qid_role="coupling",
            unit=Unit.au,
            description="ZX90 gate fidelity",
            value_type="float",
        ),
        "zx90_depolarizing_rate": OutputParameterSpec(
            qid_role="coupling",
            unit=Unit.au,
            description="Depolarization error of the ZX90 gate",
            value_type="float",
        ),
    }

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        exp = self.get_experiment(backend)
        label = "-".join(
            [exp.get_qubit_label(int(q)) for q in qid.split("-")]
        )  # e.g., "0-1" → "Q00-Q01"
        result = run_result.raw_result
        self.output_parameters["zx90_gate_fidelity"].value = result[label]["gate_fidelity"]
        self.output_parameters["zx90_gate_fidelity"].error = result[label]["gate_fidelity_err"]
        self.output_parameters["zx90_depolarizing_rate"].value = result[label]["rb_fit_result"][
            "depolarizing_rate"
        ]
        output_parameters = self.attach_execution_id(execution_id)
        figures = [result[label]["fig"]]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        control, target = (exp.get_qubit_label(int(q)) for q in qid.split("-"))
        label = f"{control}-{target}"
        x90 = {
            control: exp.drag_hpi_pulse[control],
            target: exp.drag_hpi_pulse[target],
        }
        x180 = {control: exp.drag_pi_pulse[control]}
        zx90 = {label: exp.zx90(control, target, x180=x180, **self._resolved_zx90_kwargs())}
        result = exp.interleaved_randomized_benchmarking(
            targets=label,
            interleaved_clifford="ZX90",
            interleaved_waveform=zx90,
            zx90=zx90,
            x90=x90,
            n_trials=self.run_parameters["n_trials"].get_value(),
            save_image=False,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
        )
        self.save_calibration(backend)
        r2 = result[label]["rb_fit_result"]["r2"]
        return RunResult(raw_result=result, r2={qid: r2})
