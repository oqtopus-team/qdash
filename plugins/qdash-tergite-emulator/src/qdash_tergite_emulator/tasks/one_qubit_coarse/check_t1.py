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


class CheckT1(TergiteEmulatorTask):
    """Measure the energy relaxation time with the Tergite ``t1`` node."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    node: ClassVar[str] = "t1"
    plot_x: ClassVar[str] = "delays"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the Tergite Tuner t1 node in dummy mode: it waits a range of delays after "
            "the stored pi pulse before reading out, repeats the sweep, fits the exponential "
            "decay, and writes the averaged T1."
        ),
        when_to_use="Run it after CheckRabi (and CheckRamsey) to characterize the qubit.",
        prerequisites=(
            "readout_frequency stored by CheckResonatorSpectroscopy.",
            "qubit_frequency stored by CheckQubitSpectroscopy or CheckRamsey.",
            "pi_amplitude and pi_duration stored by CheckRabi.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency,
        params.qubit_frequency,
        params.pi_amplitude,
        params.pi_duration,
    )
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.t1.with_description("T1 fitted by Tergite from the averaged decay"),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)
