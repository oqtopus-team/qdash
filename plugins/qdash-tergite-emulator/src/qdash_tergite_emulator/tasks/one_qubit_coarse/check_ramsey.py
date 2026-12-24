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


class CheckRamsey(TergiteEmulatorTask):
    """Refine the qubit frequency with the Tergite ``ramsey_correction`` node."""

    name: str = "CheckRamsey"
    task_type: str = "qubit"
    node: ClassVar[str] = "ramsey_correction"
    plot_x: ClassVar[str] = "ramsey_delays"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the Tergite Tuner ramsey_correction node in dummy mode: it records Ramsey "
            "fringes over several artificial detunings with the stored pi pulse, fits the "
            "qubit's detuning, and writes the stored qubit_frequency corrected by it."
        ),
        when_to_use=(
            "Run it after CheckRabi to refine the qubit_frequency that CheckQubitSpectroscopy "
            "found."
        ),
        prerequisites=(
            "readout_frequency stored by CheckResonatorSpectroscopy.",
            "qubit_frequency stored by CheckQubitSpectroscopy.",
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
        params.qubit_frequency.with_description(
            "Qubit 0-1 frequency refined by Tergite Ramsey correction"
        ),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)
