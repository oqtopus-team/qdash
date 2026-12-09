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
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import (
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash.workflow.calibtasks.qubex.benchmark._irb_common import InterleavedRBTask


class X90InterleavedRandomizedBenchmarking(InterleavedRBTask):
    """Task to perform X90 interleaved randomized benchmarking."""

    name: str = "X90InterleavedRandomizedBenchmarking"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Interleaves the DRAG X90 gate between random single-qubit Cliffords and writes the"
            " x90_gate_fidelity and x90_depolarizing_rate relative to the reference decay."
        ),
        when_to_use="Run it after RandomizedBenchmarking to isolate the error of the X90 gate.",
        prerequisites=(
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
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.drag_hpi_amplitude,
        params.drag_hpi_duration.required(parameter_aliases=("drag_hpi_length",)),
        params.drag_hpi_beta,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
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
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.x90_gate_fidelity,
        params.x90_depolarizing_rate,
    )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        return self._postprocess_interleaved_rb(
            execution_id,
            run_result,
            label,
            fidelity_name="x90_gate_fidelity",
            depolarizing_rate_name="x90_depolarizing_rate",
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the X90 interleaved randomized benchmarking task with timeout."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        self._apply_readout_amplitude(exp, label)
        x90 = {label: exp.drag_hpi_pulse[label]}
        return self._run_interleaved_rb(
            backend,
            exp,
            qid,
            label,
            interleaved_clifford="X90",
            interleaved_waveform=x90,
            x90=x90,
        )
