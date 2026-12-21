from functools import cached_property
from typing import Any, ClassVar

import numpy as np
from qubex.measurement.measurement_defaults import (
    DEFAULT_INTERVAL,
    DEFAULT_SHOTS,
)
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
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
    per_qubit_postprocess,
)
from qdash_qubex.tasks.base import (
    QubexTask,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)


class CheckT1(QubexTask):
    """Task to check the T1 time."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Measures the energy relaxation time T1 by exciting the qubit with two half-pi "
            "pulses and fitting the decay over a logarithmic delay sweep, then writes t1 in "
            "microseconds."
        ),
        when_to_use=(
            "Run it to characterize or track T1 once the half-pi pulse is calibrated. Use "
            "CheckT1Average when a single measurement is too noisy to compare."
        ),
        prerequisites=(
            (
                "Rabi parameters from a CheckRabi run under the current readout_duration, with "
                "rabi_r2 at or above the R² threshold; they normalize the IQ data."
            ),
            "hpi_amplitude and hpi_duration stored by CreateHPIPulse.",
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.hpi_amplitude,
        params.hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
        # RabiParam normalizes measured IQ values; its readout duration is validated.
        **required_rabi_normalization_inputs(),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "time_range": RunParameterSpec(
            unit=Unit.ns,
            value_type="np.logspace",
            default=(np.log10(100), np.log10(500 * 1000), 51),
            description="Time range for T1 time",
        ),
        "shots": RunParameterSpec(
            unit=Unit.none,
            value_type="int",
            default=DEFAULT_SHOTS,
            description="Number of shots for T1 time",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for T1 time",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1,
    )

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        self.output_parameters["t1"].value = result.data[label].t1 * 0.001  # convert to μs
        self.output_parameters["t1"].error = result.data[label].t1_err * 0.001  # convert to μs
        output_parameters = self.attach_execution_id(execution_id)
        figures = [result.data[label].fit()["fig"]]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        labels = [exp.get_qubit_label(int(qid))]
        readout_amp_param = self.input_parameters["readout_amplitude"]
        exp.params.readout_amplitude[labels[0]] = readout_amp_param.value

        result = exp.t1_experiment(
            time_range=self.run_parameters["time_range"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            targets=labels,
        )

        self.save_calibration(backend)
        r2 = result.data[exp.get_qubit_label(int(qid))].r2
        return RunResult(raw_result=result, r2={qid: r2})

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, one T1 call per group.

        One long delay sweep per target; fewer targets a call keep its waveforms in memory.
        """
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            max_targets_per_acquisition=LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Measure every group qubit's T1 in one Qubex call, as ``run`` does for one."""
        labels = self.batch_runner.apply_input_amplitudes(backend, qids, ("readout_amplitude",))
        result = self.get_experiment(backend).t1_experiment(
            time_range=self.run_parameters["time_range"].get_value(),
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            targets=labels,
        )
        return dict.fromkeys(qids, result)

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
