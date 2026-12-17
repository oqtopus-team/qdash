from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RawDataPolicy,
    RunParameterSpec,
    RunResult,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask


class LinkUp(QubexTask):
    """Task to link up the box."""

    name: str = "LinkUp"
    task_type: str = "global"
    # Configures or inspects the setup; the run measures nothing to save as raw data.
    raw_data_policy: ClassVar[RawDataPolicy] = "none"
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        exp.linkup()
        self.save_calibration(backend)
        return RunResult(raw_result=None)
