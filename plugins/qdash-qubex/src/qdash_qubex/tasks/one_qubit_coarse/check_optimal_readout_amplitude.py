from functools import cached_property
from typing import ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
    outputs,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks import params
from qdash_qubex.tasks._multiplexed.one_qubit import (
    OneQubitBatchRunner,
    per_qubit_postprocess,
)
from qdash_qubex.tasks.base import QubexTask, readout_duration_run_parameter


class CheckOptimalReadoutAmplitude(QubexTask):
    """Task to check the Optimal Readout Amplitude"""

    name: str = "CheckOptimalReadoutAmplitude"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Sweeps readout amplitude (0.01 to 0.25 by default), measures single-shot IQ data "
            "for prepared 0 and 1 states, and writes the smallest readout_amplitude whose GMM "
            "assignment fidelity reaches 99% of the peak."
        ),
        when_to_use=(
            "Run it during fine calibration once pi pulses exist, together with "
            "CheckOptimalReadoutFrequency, then re-run Configure so later tasks use the new "
            "value."
        ),
        prerequisites=(
            (
                "No declared inputs: it uses the frequencies and pi pulse already in the Qubex "
                "session, so run it after Configure and the pulse calibrations in the same "
                "flow."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "amplitude_range": RunParameterSpec(
            unit=Unit.au,
            value_type="np.arange",
            default=(0.01, 0.25, 0.01),
            description="Readout amplitude range",
        ),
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
        params.readout_amplitude.with_description("Optimal Readout Amplitude"),
    )

    @override
    @per_qubit_postprocess
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Process the results of the task."""
        result = run_result.raw_result
        label = self.get_qubit_label(backend, qid)
        self.output_parameters["readout_amplitude"].value = result["optimal_amplitude"]
        output_parameters = self.attach_execution_id(execution_id)
        fig1 = result.figures["readout_fidelity"]
        fig2 = result.figures[f"{label}_prepared_0"]
        fig3 = result.figures[f"{label}_prepared_1"]
        figures = [fig1, fig2, fig3]
        return PostProcessResult(output_parameters=output_parameters, figures=figures)

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        """Run the task."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        # Apply frequency override if qubit_frequency was explicitly provided
        with self._apply_frequency_override(backend, qid):
            result = exp.find_optimal_readout_amplitude(
                target=label,
                amplitude_range=self.run_parameters["amplitude_range"].get_value(),
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
            )

        self.save_calibration(backend)
        return RunResult(raw_result=result)

    @cached_property
    @override
    def batch_strategy(self) -> OneQubitBatchRunner:
        """Runs every batch, each qubit of a group in turn; ``run`` reports no R².

        Qubex's find_optimal_readout_amplitude takes one target.
        """
        return OneQubitBatchRunner(self, reports_r2=False)
