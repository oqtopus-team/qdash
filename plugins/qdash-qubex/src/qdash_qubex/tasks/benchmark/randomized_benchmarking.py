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
    RBTask,
    check_drag_hpi_pulse,
    group_x90,
)


class RandomizedBenchmarking(RBTask):
    """Task to perform randomized benchmarking."""

    name: str = "RandomizedBenchmarking"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs single-qubit Clifford randomized benchmarking built from the DRAG half-pi "
            "pulse and writes the average_gate_fidelity and depolarizing_rate from the Qubex "
            "decay fit."
        ),
        when_to_use=(
            "Run it after fine calibration to benchmark single-qubit gates as a whole; use "
            "X90InterleavedRandomizedBenchmarkingV2 for the X90 gate alone."
        ),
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
        params.average_gate_fidelity,
        params.depolarizing_rate,
    )

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        self.output_parameters["average_gate_fidelity"].value = result[label]["avg_gate_fidelity"]
        self.output_parameters["average_gate_fidelity"].error = result[label][
            "avg_gate_fidelity_err"
        ]
        self.output_parameters["depolarizing_rate"].value = result[label]["depolarizing_rate"]
        output_parameters = self.attach_execution_id(execution_id)
        figures = [result[label]["fig"]]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        self._apply_readout_amplitude(exp, label)
        x90 = {label: exp.drag_hpi_pulse[label]}
        result = exp.randomized_benchmarking(
            targets=label,
            x90=x90,
            **self._rb_sampling_kwargs(),
        )
        self.save_calibration(backend)
        r2 = result[label]["r2"]
        return RunResult(raw_result=result, r2={qid: r2})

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
        """Benchmark every group qubit at once, in parallel, as ``run`` does for one."""
        labels, x90 = group_x90(self.batch_runner, backend, qids)
        result = self.get_experiment(backend).randomized_benchmarking(
            targets=labels,
            x90=x90,
            in_parallel=True,
            **self._rb_sampling_kwargs(),
        )
        return dict.fromkeys(qids, result)

    def _group_r2(self, backend: QubexBackend, qid: str, result: Any) -> float | None:
        return optional_r2(result[self.get_qubit_label(backend, qid)]["r2"])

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
