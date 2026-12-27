from __future__ import annotations

from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    InputParameterSpec,
    OutputParameterSpec,
    RunResult,
    TaskDocumentation,
    outputs,
)
from qdash_tergite_emulator.tasks import params
from qdash_tergite_emulator.tasks.base import TergiteEmulatorTask


class CheckResonatorSpectroscopy(TergiteEmulatorTask):
    """Find the readout resonator with the Tergite ``resonator_spectroscopy`` node."""

    name: str = "CheckResonatorSpectroscopy"
    task_type: str = "qubit"
    node: ClassVar[str] = "resonator_spectroscopy"
    plot_x: ClassVar[str] = "ro_frequencies"
    plot_marker: ClassVar[str | None] = "readout_frequency"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the Tergite Tuner resonator_spectroscopy node in dummy mode: it sweeps the "
            "readout frequency 4 MHz around the resonator prior, fits the resonator, and "
            "writes the fitted readout_frequency."
        ),
        when_to_use=(
            "Run it first on a new qubit; every later task reads the readout_frequency it stores."
        ),
        prerequisites=(),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description(
            "Readout frequency fitted by Tergite resonator spectroscopy"
        ),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)
