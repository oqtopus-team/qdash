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


class CheckRabi(TergiteEmulatorTask):
    """Calibrate the pi pulse amplitude with the Tergite ``rabi_oscillations`` node."""

    name: str = "CheckRabi"
    task_type: str = "qubit"
    node: ClassVar[str] = "rabi_oscillations"
    plot_x: ClassVar[str] = "mw_amplitudes"
    plot_marker: ClassVar[str | None] = "pi_amplitude"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Runs the Tergite Tuner rabi_oscillations node in dummy mode: it sweeps the "
            "amplitude of a fixed-length DRAG pulse at the stored qubit_frequency, fits the "
            "Rabi oscillation, and writes the pi pulse amplitude and the pulse duration it used."
        ),
        when_to_use=(
            "Run it after CheckQubitSpectroscopy to calibrate the pi pulse CheckRamsey and "
            "CheckT1 use."
        ),
        prerequisites=(
            "readout_frequency stored by CheckResonatorSpectroscopy.",
            "qubit_frequency stored by CheckQubitSpectroscopy.",
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.readout_frequency,
        params.qubit_frequency,
    )
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.pi_amplitude.with_description("Pi pulse amplitude fitted from the Rabi sweep"),
        params.pi_duration.with_description(
            "Pi pulse duration held fixed during the Rabi sweep (Tergite rxy.duration)"
        ),
    )

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)
