from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask


class CheckNoise(QubexTask):
    """Task to check the noise."""

    name: str = "CheckNoise"
    task_type: str = "global"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Captures the readout signal of every qubit in the session with the Qubex noise "
            "check, without a drive or readout tone. It writes no calibration values and "
            "attaches no figure to the task result."
        ),
        when_to_use=(
            "Run it during box setup to confirm that the readout capture path of the selected "
            "qubits works before spectroscopy."
        ),
        prerequisites=("The boxes are connected and configured, for example by ConfigureAll.",),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept()

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        exp.check_noise()
        return RunResult(raw_result=None)
