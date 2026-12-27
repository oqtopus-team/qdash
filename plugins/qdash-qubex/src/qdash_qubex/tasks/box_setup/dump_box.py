from typing import Any, ClassVar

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


class DumpBox(QubexTask):
    """DumpBox class to dump the box information."""

    name: str = "DumpBox"
    task_type: str = "global"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Reads the current hardware configuration of each box in the session through the "
            "Qubex box dump. It writes no calibration values and attaches no dump to the task "
            "result."
        ),
        when_to_use="Run it when debugging box setup, to check that every box answers a dump.",
        prerequisites=(
            "The session's boxes are reachable and their Qubex backend supports box dumps.",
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
        box_info: dict[str, Any] = {}
        for _id in exp.box_ids:
            box_info = {_id: exp.tool.dump_box(_id)}
        return RunResult(raw_result=box_info)
