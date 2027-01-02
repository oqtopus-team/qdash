"""Paired interleaved randomized benchmarking for ZX90."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qubex import params
from qdash_qubex.tasks._multiplexed.two_qubit import TwoQubitBatchRunner
from qdash_qubex.tasks.base import readout_duration_run_parameter
from qdash_qubex.tasks.benchmark.paired_interleaved_randomized_benchmarking import (
    PairedIRBTask,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import RunResult
    from qdash_qubex.backend import QubexBackend


class ZX90InterleavedRandomizedBenchmarkingV2(PairedIRBTask):
    """Measure ZX90 gate fidelity with paired interleaved randomized benchmarking."""

    name: str = "ZX90InterleavedRandomizedBenchmarkingV2"
    task_type: str = "coupling"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures paired reference and interleaved ZX90 decay on a fixed Clifford grid "
            "and stores zx90_gate_fidelity_v2 with paired-bootstrap uncertainty."
        ),
        when_to_use="Run after CreateZX90 and CheckZX90 to measure two-qubit ZX90 fidelity.",
        prerequisites=(
            "DRAG half-pi pulses on both qubits and a DRAG pi pulse on the control qubit.",
            "Calibrated CR and ZX90 parameters from CreateZX90 for the control-target pair.",
            "State classifiers from ReadoutClassification loaded for both qubits.",
        ),
    )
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
        # Control qubit parameters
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
        # Target qubit parameters
        target_drag_hpi_amplitude=params.drag_hpi_amplitude.role("target"),
        target_drag_hpi_duration=params.drag_hpi_duration.role("target").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        target_drag_hpi_beta=params.drag_hpi_beta.role("target"),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "n_cliffords_range": RunParameterSpec(
            value_type="list",
            default=None,
            description="Increasing list of Clifford lengths. Uses the Qubex fixed grid when unset.",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
        "n_trials": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=30,
            description="Number of paired trials per Clifford length (at least four)",
        ),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.zx90_gate_fidelity_v2.role("coupling"),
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
        x90 = {qubit: exp.drag_hpi_pulse[qubit] for qubit in (control, target)}
        x180 = {control: exp.drag_pi_pulse[control]}
        zx90 = exp.zx90(control, target, x180=x180, **self._resolved_zx90_kwargs())
        return self._run_paired_irb(
            backend,
            exp,
            qid,
            label,
            interleaved_clifford="ZX90",
            interleaved_waveform=zx90,
            x90=x90,
            zx90=zx90,
        )
