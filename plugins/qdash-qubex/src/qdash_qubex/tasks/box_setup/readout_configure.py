from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask


class ReadoutConfigure(QubexTask):
    """Task to configure the box."""

    name: str = "ReadoutConfigure"
    task_type: str = "global"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Reloads the chip's experiment system from the Qubex config files, leaves out the "
            "readout frequencies of all qubits not listed in the qubits run parameter, and "
            "pushes the settings to the session's boxes. It measures nothing and writes no "
            "calibration values."
        ),
        when_to_use=(
            "Run it to apply changed readout settings to selected qubits. Control settings are "
            "pushed from the config files too; use Configure to push a single qubit."
        ),
        prerequisites=(
            "The chip's Qubex config and params files exist.",
            (
                "The qubits run parameter lists qubit IDs; with an empty list the task pushes no "
                "settings."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "qubits": RunParameterSpec(
            unit=Unit.au,
            value_type="list",
            default=[],
            description="List of qubit IDs to update readout settings",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept()

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)

        def readout_configure() -> RunResult | None:
            import numpy as np

            sys = exp.config_loader.get_experiment_system(chip_id=exp.chip_id)
            qubits = self.run_parameters["qubits"].get_value()
            if len(qubits) == 0:
                return RunResult(raw_result=None)
            qubits = [self.get_qubit_label(backend, str(int(qubit))) for qubit in qubits]
            for r in sys.resonators:
                if r.qubit not in qubits:
                    r.frequency = np.nan  # Update readout only
            exp.system_manager.set_experiment_system(sys)
            exp.system_manager.experiment_system.configure()
            exp.system_manager.push(
                exp.box_ids, confirm=False
            )  # Use config values for control, update box linked to specified qubit's readout
            return None

        readout_configure()

        return RunResult(raw_result=None)
