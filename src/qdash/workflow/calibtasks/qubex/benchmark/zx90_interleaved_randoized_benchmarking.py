from typing import ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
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
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        # CR parameters (from previous calibration)
        params.cr_duration.role("coupling"),
        params.cr_amplitude.role("control"),
        params.cr_phase.role("control"),
        params.cr_beta.role("control"),
        params.cancel_amplitude.role("target"),
        params.cancel_phase.role("target"),
        params.cancel_beta.role("target"),
        params.rotary_amplitude.role("control"),
        params.zx_rotation_rate.role("coupling"),
        params.cr_ramptime.role("coupling"),
        params.zx90_gate_time.role("coupling"),
        # Control/target RabiParams normalize IQ; validate both readout contexts.
        **required_rabi_normalization_inputs(prefix="control_", qid_role="control"),
        **required_rabi_normalization_inputs(prefix="target_", qid_role="target"),
        # Control qubit parameters
        control_qubit_frequency=params.control_frequency.role("control").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        control_drag_hpi_amplitude=params.drag_hpi_amplitude.role("control"),
        control_drag_hpi_duration=params.drag_hpi_duration.role("control").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        control_drag_hpi_beta=params.drag_hpi_beta.role("control"),
        control_drag_pi_amplitude=params.drag_pi_amplitude.role("control"),
        control_drag_pi_duration=params.drag_pi_duration.role("control").required(
            parameter_aliases=("drag_pi_length",)
        ),
        control_drag_pi_beta=params.drag_pi_beta.role("control"),
        control_readout_frequency=params.readout_frequency.role("control").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        control_readout_amplitude=params.readout_amplitude.role("control").or_default(0),
        # Target qubit parameters
        target_qubit_frequency=params.control_frequency.role("target").or_default(
            0, fallback_parameter_names=("qubit_frequency",)
        ),
        target_drag_hpi_amplitude=params.drag_hpi_amplitude.role("target"),
        target_drag_hpi_duration=params.drag_hpi_duration.role("target").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        target_drag_hpi_beta=params.drag_hpi_beta.role("target"),
        target_readout_frequency=params.readout_frequency.role("target").or_default(
            0, fallback_parameter_names=("resonator_frequency",)
        ),
        target_readout_amplitude=params.readout_amplitude.role("target").or_default(0),
    )

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.zx90_gate_fidelity.role("coupling"),
        params.zx90_depolarizing_rate.role("coupling"),
    )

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
