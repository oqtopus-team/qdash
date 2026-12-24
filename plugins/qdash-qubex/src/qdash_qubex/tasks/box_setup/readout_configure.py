from typing import ClassVar

from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunResult,
    TaskRunParams,
    Unit,
    run_param,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask


class ReadoutConfigure(QubexTask):
    """Task to configure the box."""

    name: str = "ReadoutConfigure"
    task_type: str = "global"
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}

    class RunParams(TaskRunParams):
        qubits: list[int] | None = run_param(
            [], unit=Unit.au, description="List of muxes to update readout settings"
        )

    run_params = RunParams.bind()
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
            # Raw, so qubit IDs given as integral strings such as "0" are accepted.
            qubits = self._run_value("qubits") or []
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
