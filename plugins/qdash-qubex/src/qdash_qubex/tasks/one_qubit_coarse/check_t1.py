from functools import cached_property
from typing import Any, ClassVar

import numpy as np
from qubex.measurement.measurement_defaults import (
    DEFAULT_INTERVAL,
    DEFAULT_SHOTS,
)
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
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.fit_quality import reports_fit_r2
from qdash_qubex.tasks._runtime.output_units import from_ns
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
    @reports_fit_r2
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        self.output_parameters["t1"].value = from_ns(result.data[label].t1, Unit.us)
        self.output_parameters["t1"].error = from_ns(result.data[label].t1_err, Unit.us)
        output_parameters = self.output_parameters
        figures = [result.data[label].fit()["fig"]]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        label = self.get_qubit_label(backend, qid)
        result = self._measure_t1(
            backend, {label: self._get_calibration_value("readout_amplitude")}
        )
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs every batch, one T1 call per group.

        One long delay sweep per target; fewer targets a call keep its waveforms in memory.
        """
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            max_targets_per_acquisition=LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Measure every group qubit's T1 in one Qubex call, each with its own inputs."""
        runner = self.batch_runner
        labels = [self.get_qubit_label(backend, qid) for qid in qids]
        result = self._measure_t1(
            backend,
            {
                label: runner.input_value(qid, "readout_amplitude")
                for qid, label in zip(qids, labels, strict=True)
            },
        )
        return dict.fromkeys(qids, result)

    def _measure_t1(self, backend: QubexBackend, readout_amplitudes: dict[str, float]) -> Any:
        """Measure T1 of every labelled qubit in one Qubex call: the single and batch path.

        ``readout_amplitudes`` maps each target label to its readout amplitude, applied
        for the call only, so a single run and a batch group measure the same way.
        """
        with self.session_overrides(backend, readout_amplitude=readout_amplitudes):
            return self.get_experiment(backend).t1_experiment(
                time_range=self.run_parameters["time_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                targets=list(readout_amplitudes),
            )
