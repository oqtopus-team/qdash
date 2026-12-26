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
from qdash_qubex.tasks.base import (
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash_qubex.tasks.benchmark._irb_common import InterleavedRBTask


class X180InterleavedRandomizedBenchmarking(InterleavedRBTask):
    """Task to perform X180 interleaved randomized benchmarking."""

    name: str = "X180InterleavedRandomizedBenchmarking"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Interleaves the DRAG X180 gate between random single-qubit Cliffords. Reports "
            "x180_gate_fidelity from the reference and interleaved decays and "
            "x180_depolarizing_rate from the reference RB fit."
        ),
        when_to_use="Run it after RandomizedBenchmarking to isolate the error of the X180 gate.",
        prerequisites=(
            (
                "DRAG half-pi and pi pulse parameters (drag_hpi_*, drag_pi_*) stored by "
                "CreateDRAGHPIPulse and CreateDRAGPIPulse."
            ),
            "Rabi parameters stored for the qubit at the benchmark's readout_duration.",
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
        params.drag_pi_amplitude,
        params.drag_pi_duration.required(parameter_aliases=("drag_pi_length",)),
        params.drag_pi_beta,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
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
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.x180_gate_fidelity,
        params.x180_depolarizing_rate,
    )

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self._postprocess_interleaved_rb(
            backend,
            qid,
            run_result,
            fidelity_name="x180_gate_fidelity",
            depolarizing_rate_name="x180_depolarizing_rate",
        )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        with self.session_overrides(
            backend,
            readout_amplitude={label: self.inputs[params.readout_amplitude]},
        ):
            x90 = {label: exp.drag_hpi_pulse[label]}
            x180 = {label: exp.drag_pi_pulse[label]}
            return self._run_interleaved_rb(
                backend,
                exp,
                qid,
                label,
                interleaved_clifford="X180",
                interleaved_waveform=x180,
                x90=x90,
            )
