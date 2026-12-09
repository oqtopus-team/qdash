"""Paired interleaved randomized benchmarking for X180."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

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
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex.base import (
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash.workflow.calibtasks.qubex.benchmark.paired_interleaved_randomized_benchmarking import (
    PairedIRBTask,
)

if TYPE_CHECKING:
    from qdash.workflow.calibtasks.base import RunResult
    from qdash.workflow.engine.backend.qubex import QubexBackend


class X180InterleavedRandomizedBenchmarkingV2(PairedIRBTask):
    """Measure X180 gate fidelity with paired interleaved randomized benchmarking."""

    name: str = "X180InterleavedRandomizedBenchmarkingV2"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures paired reference and interleaved X180 decay on a fixed Clifford grid "
            "and stores x180_gate_fidelity_v2 with paired-bootstrap uncertainty."
        ),
        when_to_use="Run after DRAG half-pi and pi calibration to measure X180 fidelity.",
        prerequisites=(
            "DRAG half-pi and pi pulses from CreateDRAGHPIPulse and CreateDRAGPIPulse.",
            "Rabi IQ normalization calibrated for the benchmark readout settings.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(
            fallback_parameter_names=("qubit_frequency",), greater_than=0.0
        ),
        params.drag_hpi_amplitude,
        params.drag_hpi_duration.required(parameter_aliases=("drag_hpi_length",)),
        params.drag_hpi_beta,
        params.drag_pi_amplitude,
        params.drag_pi_duration.required(parameter_aliases=("drag_pi_length",)),
        params.drag_pi_beta,
        params.readout_amplitude,
        params.readout_frequency.required(
            fallback_parameter_names=("resonator_frequency",), greater_than=0.0
        ),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "n_cliffords_range": RunParameterSpec(
            value_type="list",
            default=None,
            description="Increasing list of Clifford lengths. Uses the Qubex fixed grid when unset.",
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
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.x180_gate_fidelity_v2,
    )

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        return self._run_single_qubit(backend, qid, gate="X180")
