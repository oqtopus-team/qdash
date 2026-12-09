"""Three-state readout classification for GE/EF calibration."""

from typing import Any, ClassVar

from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.parameter_spec import inputs, outputs
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.backends.qubex import QubexBackend
from qdash.workflow.calibtasks.base import PostProcessResult, RunResult
from qdash.workflow.calibtasks.qubex import params
from qdash.workflow.calibtasks.qubex._runtime.raw_data import extract_state_classifier_raw_data
from qdash.workflow.calibtasks.qubex._runtime.validation import (
    finite_value_error,
    first_validation_error,
    require_ef_configuration,
)
from qdash.workflow.calibtasks.qubex.base import QubexTask, readout_duration_run_parameter


class EFReadoutClassification(QubexTask):
    """Build a three-state classifier for the ground, excited, and second-excited states."""

    name: str = "EFReadoutClassification"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Prepares g, e, and f states, trains a three-state Qubex classifier, saves it, and "
            "writes average_ef_readout_fidelity and per-state fidelities "
            "ef_readout_fidelity_g/e/f."
        ),
        when_to_use=(
            "Run it at the end of EF calibration, before measurements that classify f, such as "
            "CheckGEFRelaxation or CheckReadoutMIST."
        ),
        prerequisites=(
            (
                "GE and EF drive targets configured in the current session: run ConfigureEF, or"
                " start with ConfigureAll, using configuration_mode ge-ef-cr or ge-ef-fh."
            ),
            "control_frequency_ef (or ef_frequency) stored by CheckAdaptiveEFChevron.",
            "hpi_amplitude and hpi_duration stored by CreateHPIPulse.",
            "ef_hpi_amplitude and ef_hpi_duration stored by CreateEFHPIPulse.",
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.control_frequency_ef.required(fallback_parameter_names=("ef_frequency",)),
        params.hpi_amplitude,
        params.hpi_duration,
        params.ef_hpi_amplitude,
        params.ef_hpi_duration,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Shots per prepared state",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="float",
            default=DEFAULT_INTERVAL,
            description="Time interval between shots",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.average_ef_readout_fidelity,
        params.ef_readout_fidelity_g,
        params.ef_readout_fidelity_e,
        params.ef_readout_fidelity_f,
    )

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Persist a per-task snapshot of the trained classifier as a NetCDF artifact."""
        return [
            *super().extract_raw_data(run_result),
            *extract_state_classifier_raw_data(run_result.raw_result),
        ]

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        require_ef_configuration(exp, label)
        exp.params.readout_amplitude[label] = self._get_calibration_value("readout_amplitude")
        with exp.modified_frequencies(
            {
                exp.ctx.resolve_ge_label(label): self._get_calibration_value("control_frequency"),
                exp.ctx.resolve_ef_label(label): self._get_calibration_value(
                    "control_frequency_ef"
                ),
                exp.ctx.resolve_read_label(label): self._get_calibration_value("readout_frequency"),
            }
        ):
            result = exp.build_classifier(
                targets=label,
                n_states=3,
                save_dir=exp.classifier_dir,
                n_shots=self.run_parameters["shots"].get_value(),
                shot_interval=self.run_parameters["interval"].get_value(),
                readout_duration=self.run_parameters["readout_duration"].get_value(),
                plot=False,
            )
        self.save_calibration(backend)
        return RunResult(raw_result=result)

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        fidelities = result.data["readout_fidelities"][label]
        values = {
            "average_ef_readout_fidelity": result.data["average_readout_fidelity"][label],
            "ef_readout_fidelity_g": fidelities[0],
            "ef_readout_fidelity_e": fidelities[1],
            "ef_readout_fidelity_f": fidelities[2],
        }
        for name, value in values.items():
            self.output_parameters[name].value = float(value)
        figures_by_name: dict[str, Any] = getattr(result, "figures", None) or {}
        figures = [
            figures_by_name[key]
            for key in (f"{label}_prepared_0", f"{label}_prepared_1", f"{label}_prepared_2")
            if key in figures_by_name
        ]
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id),
            figures=figures,
            validation_error=first_validation_error(
                *(
                    finite_value_error(value, name, minimum=0, maximum=1)
                    for name, value in values.items()
                )
            ),
        )
