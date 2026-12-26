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


class CheckStatus(QubexTask):
    """Task to check the status of the experiment."""

    name: str = "CheckStatus"
    task_type: str = "global"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Logs the link, clock, and configuration status of the session's boxes. It writes "
            "no calibration values, and an NG status is only logged; it does not fail the task."
        ),
        when_to_use=(
            "Run it when measurements fail or look wrong, to check in the execution logs whether "
            "a box lost its link, clock synchronization, or pushed settings."
        ),
        prerequisites=(
            "The session is connected to its boxes; otherwise only a warning is logged.",
        ),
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
        result = exp.check_status()
        return RunResult(raw_result=result)
