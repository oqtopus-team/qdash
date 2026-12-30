from functools import cached_property
from typing import ClassVar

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
)
from qdash_qubex import params
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._multiplexed.two_qubit import TwoQubitBatchRunner
from qdash_qubex.tasks.base import (
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash_qubex.tasks.benchmark._irb_common import InterleavedRBTask


class ZX90InterleavedRandomizedBenchmarking(InterleavedRBTask):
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
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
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
    def rb_label(self, backend: QubexBackend, qid: str) -> str:
        """The coupling ``qid`` names: ZX90 is benchmarked on the coupling target."""
        return self.get_coupling_label(backend, qid)

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self._postprocess_interleaved_rb(
            backend,
            qid,
            run_result,
            fidelity_name="zx90_gate_fidelity",
            depolarizing_rate_name="zx90_depolarizing_rate",
        )

    @cached_property
    @override
    def batch_runner(self) -> TwoQubitBatchRunner:
        """Runs a batch of couplings in one session, saving the note once at its end."""
        return TwoQubitBatchRunner(self)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        control, target = self.get_coupling_labels(backend, qid)
        label = self.get_coupling_label(backend, qid)
        x90 = {
            control: exp.drag_hpi_pulse[control],
            target: exp.drag_hpi_pulse[target],
        }
        x180 = {control: exp.drag_pi_pulse[control]}
        zx90 = {label: exp.zx90(control, target, x180=x180, **self._resolved_zx90_kwargs())}
        return self._run_interleaved_rb(
            backend,
            exp,
            qid,
            label,
            interleaved_clifford="ZX90",
            interleaved_waveform=zx90,
            x90=x90,
            zx90=zx90,
        )
