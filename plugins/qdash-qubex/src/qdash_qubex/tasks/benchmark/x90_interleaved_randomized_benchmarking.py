from functools import cached_property, partial
from typing import Any, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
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
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
    optional_r2,
    per_qubit_postprocess,
)
from qdash_qubex.tasks.base import (
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)
from qdash_qubex.tasks.benchmark._irb_common import (
    GROUP_RB_MAX_TARGETS_PER_ACQUISITION,
    InterleavedRBTask,
    check_drag_hpi_pulse,
    group_x90,
)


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
    @per_qubit_postprocess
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

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, benchmarking each group in one Qubex call.

        The group runs in parallel; ``_irb_common`` explains what its qubits share.
        """
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            max_targets_per_acquisition=GROUP_RB_MAX_TARGETS_PER_ACQUISITION,
            check_qubit=partial(check_drag_hpi_pulse, self),
            group_r2=self._group_r2,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Benchmark every group qubit at once, in parallel, as ``run`` does for one.

        Each qubit's reference and interleaved sequences stay paired as in ``run``:
        its own X90 waveform is both its Clifford generator and its interleaved gate.
        """
        labels, x90 = group_x90(self.batch_runner, backend, qids)
        result = self.get_experiment(backend).interleaved_randomized_benchmarking(
            targets=labels,
            interleaved_clifford="X90",
            interleaved_waveform=x90,
            x90=x90,
            in_parallel=True,
            **self._rb_sampling_kwargs(),
        )
        return dict.fromkeys(qids, result)

    def _group_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        return optional_r2(result[self.get_qubit_label(backend, qid)]["rb_fit_result"]["r2"])

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        self.batch_runner.prepare_inputs(backend, qid)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        return self.batch_runner.prepared_inputs(qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        super().resolve_run_parameters(backend, qid)
        self.batch_runner.record_run_parameters(qid)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self.batch_runner.run(backend, qids)

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        raw = self.batch_runner.raw_data(run_result, qids)
        return super().extract_batch_raw_data(backend, run_result, qids) if raw is None else raw
