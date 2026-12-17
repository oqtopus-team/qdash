"""Seed a Qubex emulator project with the simulated device's parameters."""

from typing import Any, ClassVar

import plotly.graph_objects as go
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RawDataPolicy,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
)
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.tasks.base import QubexEmulatorTask


class QubexEmulatorBringUp(QubexEmulatorTask):
    """Publish the simulated device's qubit and readout parameters to calibration storage.

    The qubex tasks that run on the Qubex emulator backend read their inputs from the calibration
    database exactly as they do on hardware, and a fresh emulator project holds no values yet.
    This task stands in for the hardware bring-up (resonator and qubit spectroscopy, control
    amplitude search) that the simulator does not emulate: it writes the simulator's own
    frequencies and amplitudes once, after which the qubex chain (CheckChevron, CheckRabi,
    CreateHPIPulse, ...) resolves every required input.
    """

    name: str = "QubexEmulatorBringUp"
    task_type: str = "qubit"
    # Configures or inspects the setup; the run measures nothing to save as raw data.
    raw_data_policy: ClassVar[RawDataPolicy] = "none"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Qubex emulator utility that copies the simulator's qubit frequency, resonator "
            "frequency, and readout and control amplitudes into calibration storage. It is not "
            "a hardware measurement."
        ),
        when_to_use=(
            "Run it first in a fresh Qubex emulator project, in place of hardware bring-up, so "
            "the qubex task chain (CheckChevron, CheckRabi, ...) finds its inputs."
        ),
        prerequisites=("Only runs on the qubex_emulator backend.",),
    )
    timeout: int = 60

    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {
        "qubit_frequency": OutputParameterSpec(
            unit=Unit.GHz, description="Qubit frequency of the simulated device"
        ),
        "resonator_frequency": OutputParameterSpec(
            unit=Unit.GHz, description="Readout resonator frequency of the simulated device"
        ),
        "readout_frequency": OutputParameterSpec(
            unit=Unit.GHz, description="Readout frequency, equal to the resonator frequency"
        ),
        "readout_amplitude": OutputParameterSpec(
            unit=Unit.au, description="Readout amplitude the simulator expects"
        ),
        "control_amplitude": OutputParameterSpec(
            unit=Unit.au, description="Control amplitude the simulator expects"
        ),
    }

    @override
    def preprocess(self, backend: QubexEmulatorBackend, qid: str) -> PreProcessResult:
        """Nothing to resolve: the seed task has no inputs."""
        return PreProcessResult(input_parameters=self.input_parameters)

    @override
    def run(self, backend: QubexEmulatorBackend, qid: str) -> RunResult:
        """Read the simulated device's parameters for one qubit."""
        exp: Any = backend.get_instance()
        if not getattr(exp, "is_qubex_emulator", False):
            raise RuntimeError(f"{self.name} only runs on the qubex_emulator backend")

        label = exp.get_qubit_label(int(qid))
        resonator_frequency = float(exp.get_target(exp.get_resonator_label(int(qid))).frequency)
        return RunResult(
            raw_result={
                "label": label,
                "qubit_frequency": float(exp.get_target(label).frequency),
                "resonator_frequency": resonator_frequency,
                "readout_frequency": resonator_frequency,
                "readout_amplitude": float(exp.control_params.get_readout_amplitude(label)),
                "control_amplitude": float(exp.control_params.get_control_amplitude(label)),
            }
        )

    @override
    def postprocess(
        self, backend: QubexEmulatorBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Publish the parameters and summarise them in one table figure."""
        result = run_result.raw_result
        for name in self.output_spec:
            self.output_parameters[name].value = result[name]
        output_parameters = self.attach_execution_id(execution_id)

        names = list(self.output_spec)
        fig = go.Figure(
            data=go.Table(
                header={"values": ["Parameter", "Value", "Unit"]},
                cells={
                    "values": [
                        names,
                        [f"{result[name]:.6g}" for name in names],
                        [self.output_spec[name].unit for name in names],
                    ]
                },
            )
        )
        fig.update_layout(
            title={"text": f"Qubex emulator bring-up : Q{qid} ({result['label']})", "x": 0.5},
            width=600,
            height=320,
        )
        return PostProcessResult(output_parameters=output_parameters, figures=[fig])
