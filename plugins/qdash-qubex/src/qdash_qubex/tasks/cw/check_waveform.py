from functools import cached_property
from typing import Any, ClassVar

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
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks._runtime.batch_strategy import CallableBatchStrategy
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
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots for waveform measurement",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Shot interval for waveform measurement",
        ),
        "readout_amplitude": RunParameterSpec(
            unit=Unit.au,
            value_type="float",
            default=None,
            description="Readout pulse amplitude. Uses qubex default when unset.",
        ),
        "readout_duration": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description="Readout pulse duration. Uses qubex default when unset.",
        ),
        "readout_pre_margin": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description="Readout pre-margin. Uses qubex default when unset.",
        ),
        "readout_post_margin": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=None,
            description="Readout post-margin. Uses qubex default when unset.",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    def _optional_run_parameter(self, name: str) -> Any:
        parameter = self.run_parameters[name]
        if parameter.value is None:
            return None
        return parameter.get_value()

    def _check_waveform(self, backend: QubexBackend, targets: str | list[str]) -> Any:
        exp = self.get_experiment(backend)
        return exp.check_waveform(
            targets=targets,
            n_shots=self._optional_run_parameter("shots"),
            shot_interval=self._optional_run_parameter("interval"),
            readout_amplitude=self._optional_run_parameter("readout_amplitude"),
            readout_duration=self._optional_run_parameter("readout_duration"),
            readout_pre_margin=self._optional_run_parameter("readout_pre_margin"),
            readout_post_margin=self._optional_run_parameter("readout_post_margin"),
        )

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the waveform check result."""
        label = self.get_qubit_label(backend, qid)
        data = getattr(run_result.raw_result, "data", {})
        figure = None
        if label in data and hasattr(data[label], "plot"):
            figure = data[label].plot(return_figure=True)
        figures = [figure] if figure is not None else []
        return PostProcessResult(output_parameters={}, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        label = self.get_qubit_label(backend, qid)
        result = self._check_waveform(backend, label)
        self.save_calibration(backend)
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_strategy(self) -> CallableBatchStrategy:
        """Checks the waveforms of every batch qubit at once (see :meth:`_run_batch`)."""
        return CallableBatchStrategy(self._run_batch)

    def _run_batch(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        """Run the task for a batch of qubits."""
        labels = [self.get_qubit_label(backend, qid) for qid in qids]
        result = self._check_waveform(backend, labels)
        self.save_calibration(backend)
        return RunResult(raw_result=result)
