"""A task another plugin contributes to the ``frozen_lab`` backend.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunResult,
    TaskDocumentation,
    Unit,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


class CheckFrozenAddOn(BaseTask):
    """Score the qubit; fails validation for qubit ``"9"`` to exercise result handling."""

    name: str = "CheckFrozenAddOn"
    backend: str = "frozen_lab"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="An add-on task from a task-only plugin."
    )
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "frozen_score": OutputParameterSpec(unit=Unit.percent, description="Score")
    }

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.output_parameters["frozen_score"].value = 90.0 + float(qid)
        error = "Frozen add-on cannot score qubit 9" if qid == "9" else None
        return PostProcessResult(output_parameters=self.output_parameters, validation_error=error)


TASK_CATALOG: tuple[type[BaseTask], ...] = (CheckFrozenAddOn,)
