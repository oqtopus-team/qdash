from functools import cached_property
from typing import Any, ClassVar, Final

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    PreProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    inputs,
    outputs,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
    per_qubit_postprocess,
)
from qdash_qubex.tasks._runtime.input_loading import (
    qubit_role_data_sources,
    resolve_available_inputs,
)
from qdash_qubex.tasks.base import QubexTask, readout_duration_run_parameter

# Looked up, not declared: the task requires no inputs, but uses the readout
# amplitude CheckOptimalReadoutAmplitude stored for the qubit when there is one.
_STORED_READOUT_AMPLITUDE: Final = inputs(params.readout_amplitude)
_READOUT_AMPLITUDE: Final = "readout_amplitude"


class CheckOptimalReadoutFrequency(QubexTask):
    """Task to check the Optimal Readout Frequency"""

    name: str = "CheckOptimalReadoutFrequency"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps the readout frequency around the resonator, measures single-shot IQ data "
            "for prepared 0 and 1 states, and writes the lowest readout_frequency whose GMM "
            "assignment fidelity reaches 99% of the peak."
        ),
        when_to_use=(
            "Run it during fine calibration once pi pulses exist, then re-run Configure so "
            "later tasks use the new frequency."
        ),
        prerequisites=(
            (
                "No declared inputs: it uses the frequencies, readout amplitude, and pi pulse "
                "already in the Qubex session."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots for Rabi oscillation",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval for Rabi oscillation",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.readout_frequency.with_description("Optimal Readout Frequency"),
    )

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        result = run_result.raw_result
        self.output_parameters["readout_frequency"].value = result.data["optimal_frequency"]
        output_parameters = self.attach_execution_id(execution_id)
        fig = result.data["fig"]
        figures = [fig]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        # Apply frequency override if qubit_frequency was explicitly provided
        with self._apply_frequency_override(backend, qid):
            result = exp.find_optimal_readout_frequency(
                target=label,
                readout_amplitude=self._readout_amplitude(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                objective="fidelity",
            )

        self.save_calibration(backend)
        return RunResult(raw_result=result)

    @override
    def preprocess(self, backend: QubexBackend, qid: str) -> PreProcessResult:
        """Resolve the qubit's stored readout amplitude into the recorded inputs.

        CheckOptimalReadoutAmplitude stores a new amplitude without changing the
        Qubex session, which keeps the one it loaded until Configure runs again;
        resolving the stored value lets a later run in the same session use it.
        It is recorded with the inputs, so a re-execution replays the amplitude of
        the original run (its snapshot), never the current one; a snapshot without
        it uses the Qubex session's.
        """
        result = super().preprocess(backend, qid)
        if self.input_parameters_from_snapshot or _READOUT_AMPLITUDE in self.input_parameters:
            return result
        stored = self._stored_readout_amplitude(backend, qid)
        if stored is not None:
            self.input_parameters[_READOUT_AMPLITUDE] = stored
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    def _readout_amplitude(self) -> float | None:
        """The resolved readout amplitude, or ``None`` to use the Qubex session's."""
        parameter = self.input_parameters.get(_READOUT_AMPLITUDE)
        return None if parameter is None or parameter.value is None else float(parameter.value)

    def _stored_readout_amplitude(
        self, backend: QubexBackend, qid: str
    ) -> InputParameterModel | None:
        """The qubit's stored readout amplitude, or ``None`` when it has none."""
        if not backend.config.get("project_id") or not backend.config.get("chip_id"):
            return None
        stored = resolve_available_inputs(
            _STORED_READOUT_AMPLITUDE,
            qubit_role_data_sources(backend.get_qubit_calibration_data(qid)),
        ).get(_READOUT_AMPLITUDE)
        return None if stored is None or stored.value is None else stored

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, each qubit of a group in turn; ``run`` reports no R².

        Qubex's find_optimal_readout_frequency takes one target.
        """
        return OneQubitBatchRunner(self, reports_r2=False)

    @override
    def prepare_batch_inputs(self, backend: QubexBackend, qid: str) -> None:
        self.batch_runner.prepare_inputs(backend, qid)

    def batch_input_parameters(self, qid: str) -> dict[str, InputParameterModel] | None:
        return self.batch_runner.prepared_inputs(qid)

    @override
    def resolve_run_parameters(self, backend: QubexBackend, qid: str) -> None:
        super().resolve_run_parameters(backend, qid)
        self.batch_runner.record_run_parameters(qid)

    @override
    def batch_run(self, backend: QubexBackend, qids: list[str]) -> RunResult:
        return self.batch_runner.run(backend, qids)

    @override
    def extract_batch_raw_data(
        self, backend: QubexBackend, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        raw = self.batch_runner.raw_data(run_result, qids)
        return super().extract_batch_raw_data(backend, run_result, qids) if raw is None else raw
