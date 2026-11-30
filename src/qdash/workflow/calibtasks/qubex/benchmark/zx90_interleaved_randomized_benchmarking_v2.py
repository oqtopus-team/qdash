"""Paired interleaved randomized benchmarking for ZX90."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL

from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.qubex.base import readout_duration_run_parameter
from qdash.workflow.calibtasks.qubex.benchmark.paired_interleaved_randomized_benchmarking import (
    PairedIRBTask,
)

if TYPE_CHECKING:
    from qdash.workflow.calibtasks.base import RunResult
    from qdash.workflow.engine.backend.qubex import QubexBackend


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
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        # Control qubit parameters
        "control_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="control",
            unit="a.u.",
        ),
        "control_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="control",
            unit="ns",
        ),
        "control_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="control",
            unit="a.u.",
        ),
        "control_drag_pi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_pi_amplitude",
            qid_role="control",
            unit="a.u.",
        ),
        "control_drag_pi_duration": InputParameterSpec.required_database(
            parameter_name="drag_pi_duration",
            parameter_aliases=("drag_pi_length",),
            qid_role="control",
            unit="ns",
        ),
        "control_drag_pi_beta": InputParameterSpec.required_database(
            parameter_name="drag_pi_beta",
            qid_role="control",
            unit="a.u.",
        ),
        # Target qubit parameters
        "target_drag_hpi_amplitude": InputParameterSpec.required_database(
            parameter_name="drag_hpi_amplitude",
            qid_role="target",
            unit="a.u.",
        ),
        "target_drag_hpi_duration": InputParameterSpec.required_database(
            parameter_name="drag_hpi_duration",
            parameter_aliases=("drag_hpi_length",),
            qid_role="target",
            unit="ns",
        ),
        "target_drag_hpi_beta": InputParameterSpec.required_database(
            parameter_name="drag_hpi_beta",
            qid_role="target",
            unit="a.u.",
        ),
        # CR parameters (from previous calibration)
        "cr_duration": InputParameterSpec.required_database(
            parameter_name="cr_duration", qid_role="coupling", unit="ns"
        ),
        "cr_amplitude": InputParameterSpec.required_database(
            parameter_name="cr_amplitude",
            qid_role="control",
            unit="a.u.",
        ),
        "cr_phase": InputParameterSpec.required_database(
            parameter_name="cr_phase",
            qid_role="control",
            unit="a.u.",
        ),
        "cr_beta": InputParameterSpec.required_database(
            parameter_name="cr_beta", qid_role="control", unit="a.u."
        ),
        "cancel_amplitude": InputParameterSpec.required_database(
            parameter_name="cancel_amplitude",
            qid_role="target",
            unit="a.u.",
        ),
        "cancel_phase": InputParameterSpec.required_database(
            parameter_name="cancel_phase",
            qid_role="target",
            unit="a.u.",
        ),
        "cancel_beta": InputParameterSpec.required_database(
            parameter_name="cancel_beta",
            qid_role="target",
            unit="a.u.",
        ),
        "rotary_amplitude": InputParameterSpec.required_database(
            parameter_name="rotary_amplitude",
            qid_role="control",
            unit="a.u.",
        ),
        "zx_rotation_rate": InputParameterSpec.required_database(
            parameter_name="zx_rotation_rate",
            qid_role="coupling",
            unit="a.u.",
        ),
        "cr_ramptime": InputParameterSpec.required_database(
            parameter_name="cr_ramptime", qid_role="coupling", unit="ns"
        ),
    }
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "n_cliffords_range": RunParameterSpec(
            value_type="list",
            default=None,
            description="Increasing list of Clifford lengths. Uses the Qubex fixed grid when unset.",
        ),
        "n_trials": RunParameterSpec(
            unit="a.u.",
            value_type="int",
            default=30,
            description="Number of paired trials per Clifford length (at least four)",
        ),
        "shots": RunParameterSpec(
            unit="a.u.",
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
        "interval": RunParameterSpec(
            unit="ns",
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {
        "zx90_gate_fidelity_v2": OutputParameterSpec(
            qid_role="coupling",
            unit="a.u.",
            description="ZX90 gate fidelity from paired IRB",
        ),
    }

    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        control_qid, target_qid = qid.split("-", maxsplit=1)
        control = self.get_qubit_label(backend, control_qid)
        target = self.get_qubit_label(backend, target_qid)
        label = f"{control}-{target}"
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
