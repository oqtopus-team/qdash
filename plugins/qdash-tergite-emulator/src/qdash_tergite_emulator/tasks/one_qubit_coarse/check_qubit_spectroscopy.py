from __future__ import annotations

from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    RunResult,
    TaskDocumentation,
    inputs,
    outputs,
)
from qdash_tergite_emulator.tasks import params
from qdash_tergite_emulator.tasks.base import TergiteEmulatorTask


class CheckQubitSpectroscopy(TergiteEmulatorTask):
    """Find the qubit's 0-1 transition with the Tergite ``qubit_01_spectroscopy`` node."""

    name: str = "CheckQubitSpectroscopy"
    task_type: str = "qubit"
    node: ClassVar[str] = "qubit_01_spectroscopy"
    plot_x: ClassVar[str] = "spec_frequencies"
    plot_marker: ClassVar[str | None] = "qubit_frequency"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the Tergite Tuner qubit_01_spectroscopy node in dummy mode: it reads out at "
            "the stored readout_frequency, sweeps a spectroscopy tone 6 MHz around the qubit "
            "prior at several amplitudes, and writes the fitted qubit_frequency."
        ),
        when_to_use=(
            "Run it after CheckResonatorSpectroscopy to locate the qubit before CheckRabi."
        ),
        prerequisites=("readout_frequency stored by CheckResonatorSpectroscopy.",),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(params.readout_frequency)
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.qubit_frequency.with_description(
            "Qubit 0-1 frequency fitted by Tergite qubit spectroscopy"
        ),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)
