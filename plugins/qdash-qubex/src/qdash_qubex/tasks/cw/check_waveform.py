from functools import cached_property
from typing import Any, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunResult,
    TaskDocumentation,
    TaskRunParams,
    Unit,
    run_param,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._runtime.batch_runner import CallableBatchRunner
from qdash_qubex.tasks.base import QubexTask


class CheckWaveform(QubexTask):
    """Task to check readout waveforms."""

    name: str = "CheckWaveform"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Captures and plots the averaged readout waveform for each target qubit with Qubex "
            "check_waveform. It writes no calibration values."
        ),
        when_to_use=(
            "Run it to inspect readout timing and signal level, for example after capture delay"
            " correction or when readout looks wrong. Readout amplitude, duration, and margins "
            "default to the Qubex session values."
        ),
        prerequisites=("None from calibration storage.",),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}

    class RunParams(TaskRunParams):
        # A blank shots or interval passes None so Qubex uses its default. The interval
        # default is the integral float Qubex declares, recorded as written.
        shots: int | None = run_param(
            CALIBRATION_SHOTS,
            unit=Unit.au,
            description="Number of shots for waveform measurement",
        )
        interval: int | None = run_param(
            DEFAULT_INTERVAL,
            unit=Unit.ns,
            description="Shot interval for waveform measurement",
        )
        readout_amplitude: float | None = run_param(
            None,
            unit=Unit.au,
            description="Readout pulse amplitude. Uses qubex default when unset.",
        )
        readout_duration: float | None = run_param(
            None,
            unit=Unit.ns,
            description="Readout pulse duration. Uses qubex default when unset.",
        )
        readout_pre_margin: float | None = run_param(
            None,
            unit=Unit.ns,
            description="Readout pre-margin. Uses qubex default when unset.",
        )
        readout_post_margin: float | None = run_param(
            None,
            unit=Unit.ns,
            description="Readout post-margin. Uses qubex default when unset.",
        )

    run_params = RunParams.bind()

    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    def _check_waveform(self, backend: QubexBackend, targets: str | list[str]) -> Any:
        exp = self.get_experiment(backend)
        run_params = self.run_params
        return exp.check_waveform(
            targets=targets,
            n_shots=run_params.shots,
            shot_interval=run_params.interval,
            readout_amplitude=run_params.readout_amplitude,
            readout_duration=run_params.readout_duration,
            readout_pre_margin=run_params.readout_pre_margin,
            readout_post_margin=run_params.readout_post_margin,
        )

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        """Process the waveform check result."""
        label = self.get_qubit_label(backend, qid)
        data = getattr(run_result.raw_result, "data", {})
        figure = None
        if label in data and hasattr(data[label], "plot"):
            figure = data[label].plot(return_figure=True)
        figures = [figure] if figure is not None else []
        return self.accept(figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        label = self.get_qubit_label(backend, qid)
        result = self._check_waveform(backend, label)
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_runner(self) -> CallableBatchRunner:
        """Checks the waveforms of every batch qubit at once (see :meth:`_run_batch`)."""
        return CallableBatchRunner(self, self._run_batch)

    def _run_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits."""
        labels = [self.get_qubit_label(backend, qid) for qid in qids]
        result = self._check_waveform(backend, labels)
        return RunResult(raw_result=result)
