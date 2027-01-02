"""The calibration task of the ``four_file_lab`` backend.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.5.0; never rewrite it to fit a core change.
``CheckFourFileT1`` reads the stored qubit frequency, measures one qubit, and stores its T1.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterSpec,
    OutputParameterSpec,
    ParameterDef,
    PostProcessResult,
    RunResult,
    Unit,
    inputs,
    outputs,
)

from .backend import FourFileLabBackend

if TYPE_CHECKING:
    from collections.abc import Mapping

qubit_frequency = ParameterDef(name="qubit_frequency", unit=Unit.GHz, description="Qubit freq")
t1 = ParameterDef(name="t1", unit=Unit.us, description="T1 time")


class CheckFourFileT1(BaseTask):
    """Measure T1 at the stored qubit frequency."""

    name: str = "CheckFourFileT1"
    backend: str = "four_file_lab"
    task_type: str = "qubit"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = inputs(qubit_frequency.required())
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = outputs(t1)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        if not isinstance(backend, FourFileLabBackend):
            msg = f"CheckFourFileT1 runs on the four_file_lab backend, not {backend.name!r}"
            raise TypeError(msg)
        frequency = self.inputs[qubit_frequency]
        return RunResult(raw_result={"t1_us": backend.measure_t1_us(qid, frequency)})

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={t1: run_result.raw_result["t1_us"]})
