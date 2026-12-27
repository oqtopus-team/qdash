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


class LinkUp(QubexTask):
    """Task to link up the box."""

    name: str = "LinkUp"
    task_type: str = "global"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Links up every box in the session and synchronizes their clocks. It measures "
            "nothing and writes no calibration values."
        ),
        when_to_use=(
            "Run it at the start of box setup to check box links and synchronize clocks before "
            "Configure or ConfigureAll. On QuEL-1, recover a dropped link with relinkup first."
        ),
        prerequisites=(
            "The session's boxes are powered on, reachable, and use a backend with link-up.",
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
        exp.linkup()
        return RunResult(raw_result=None)
