from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RawDataPolicy,
    RunParameterSpec,
    RunResult,
    Unit,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask


class ReadoutConfigure(QubexTask):
    """Task to configure the box."""

    name: str = "ReadoutConfigure"
    task_type: str = "global"
    # Configures or inspects the setup; the run measures nothing to save as raw data.
    raw_data_policy: ClassVar[RawDataPolicy] = "none"
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "qubits": RunParameterSpec(
            unit=Unit.au,
            value_type="list",
            default=[],
            description="List of muxes to update readout settings",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)

        def readout_configure() -> RunResult | None:
            import numpy as np

            sys = exp.config_loader.get_experiment_system(chip_id=exp.chip_id)
            qubits = self.run_parameters["qubits"].get_value()
            if len(qubits) == 0:
                return RunResult(raw_result=None)
            qubits = [exp.get_qubit_label(int(qid)) for qid in qubits]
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
