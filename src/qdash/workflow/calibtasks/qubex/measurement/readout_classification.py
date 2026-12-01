from typing import Any, ClassVar

import numpy as np
import numpy.typing as npt
import plotly.graph_objs as go
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex.base import (
    QubexTask,
    readout_duration_run_parameter,
)
from qdash.workflow.calibtasks.qubex.raw_data import extract_state_classifier_raw_data
from qdash.workflow.calibtasks.qubex.validation import finite_value_error, first_validation_error
from qdash.workflow.engine.backend.qubex import QubexBackend


class ReadoutClassification(QubexTask):
    """Task to classify the readout."""

    name: str = "ReadoutClassification"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Prepares 0 and 1 states, trains the Qubex state classifier (k-means or GMM, as the"
            " session configures), saves it for later measurements, and writes "
            "average_readout_fidelity, readout_fidelity_0, and readout_fidelity_1."
        ),
        when_to_use=(
            "Run it after readout and pulse calibration to quantify two-state assignment "
            "fidelity and refresh the classifier that subsequent Qubex measurements use."
        ),
        prerequisites=(
            (
                "drag_hpi_amplitude, drag_hpi_duration, and drag_hpi_beta stored by "
                "CreateDRAGHPIPulse."
            ),
            (
                "control_frequency (or qubit_frequency), readout_frequency (or "
                "resonator_frequency), and readout_amplitude are stored for the qubit."
            ),
        ),
    )

    # High resolution for accurate threshold detection
    GRID_RESOLUTION: int = 2001
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {
        "control_frequency": InputParameterSpec.required_database(
            fallback_parameter_names=("qubit_frequency",)
        ),
        "drag_hpi_amplitude": InputParameterSpec.required_database(),
        "drag_hpi_duration": InputParameterSpec.required_database(
            parameter_aliases=("drag_hpi_length",)
        ),
        "drag_hpi_beta": InputParameterSpec.required_database(),
        "readout_amplitude": InputParameterSpec.required_database(),
        "readout_frequency": InputParameterSpec.required_database(
            fallback_parameter_names=("resonator_frequency",)
        ),
    }
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "readout_duration": readout_duration_run_parameter(),
        "shots": RunParameterSpec(
            unit=Unit.au,
            value_type="int",
            default=CALIBRATION_SHOTS,
            description="Number of shots",
        ),
        "interval": RunParameterSpec(
            unit=Unit.ns,
            value_type="int",
            default=DEFAULT_INTERVAL,
            description="Time interval",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {
        "average_readout_fidelity": OutputParameterSpec(
            unit=Unit.au,
            description="Average readout fidelity",
        ),
        "readout_fidelity_0": OutputParameterSpec(
            unit=Unit.au,
            description="Readout fidelity with preparation state 0",
        ),
        "readout_fidelity_1": OutputParameterSpec(
            unit=Unit.au,
            description="Readout fidelity with preparation state 1",
        ),
    }

    def plot_section_from_result(
        self, backend: QubexBackend, result: dict[str, Any], qid: str, bins: int = 60
    ) -> go.Figure:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        clf = result["classifiers"][label]
        z0 = result["data"][label][label][0]
        z1 = result["data"][label][label][1]

        # Discrimination axis (c0→c1) and midpoint m
        c0, c1 = clf.centers[0], clf.centers[1]

        # Validate that classifier centers are different
        if abs(c1 - c0) == 0:
            raise ValueError("Classifier centers are identical, cannot compute discrimination axis")

        u = (c1 - c0) / abs(c1 - c0)
        m = 0.5 * (c0 + c1)

        # Projection function (cross-section)
        def proj(z: npt.NDArray[Any]) -> npt.NDArray[np.floating[Any]]:
            """Project complex data onto discrimination axis."""
            return np.real((z - m) * np.conj(u))

        t0, t1 = proj(z0), proj(z1)

        # Validate that data arrays are not empty
        if len(t0) == 0 or len(t1) == 0:
            raise ValueError("No data points available for visualization")
        mu0, mu1 = proj(np.array([c0]))[0], proj(np.array([c1]))[0]
        lo, hi = float(min(t0.min(), t1.min())), float(max(t0.max(), t1.max()))
        mid = 0.5 * (mu0 + mu1)

        # Grid points and threshold candidates: project back to IQ and predict, find label switching points
        t_grid = np.linspace(lo, hi, self.GRID_RESOLUTION)
        grid_points = m + t_grid * u  # complex
        preds = clf.predict(grid_points)

        # Find change points (threshold candidates). If multiple, choose the one closest to midpoint
        change_idx = np.where(np.diff(preds) != 0)[0]
        thr = None
        if len(change_idx):
            candidates = t_grid[change_idx]
            thr = candidates[np.argmin(np.abs(candidates - mid))]

        fig = go.Figure()
        fig.add_histogram(x=t0, nbinsx=bins, name="|0⟩", opacity=0.6)
        fig.add_histogram(x=t1, nbinsx=bins, name="|1⟩", opacity=0.6)
        if thr is not None:
            fig.add_vline(x=thr, line_dash="dash", annotation_text="threshold")
        fig.update_layout(
            title=f"Cross-section : {label} (from predict)",
            barmode="overlay",
            xaxis_title="projection along c0→c1",
            yaxis_title="count",
            width=640,
            height=360,
        )
        return fig

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        result = run_result.raw_result
        self.output_parameters["average_readout_fidelity"].value = result[
            "average_readout_fidelity"
        ][label]
        self.output_parameters["readout_fidelity_0"].value = result["readout_fidelities"][label][0]
        self.output_parameters["readout_fidelity_1"].value = result["readout_fidelities"][label][1]
        output_parameters = self.attach_execution_id(execution_id)
        prep0_fig = result.figures[f"{label}_prepared_0"].update_layout(
            title=f"State Classification: {label} (prep 0)"
        )
        prep1_fig = result.figures[f"{label}_prepared_1"].update_layout(
            title=f"State Classification: {label} (prep 1)"
        )
        figures: list[go.Figure] = [
            self.plot_section_from_result(backend, result, qid),
            prep0_fig,
            prep1_fig,
        ]
        validation_error = first_validation_error(
            finite_value_error(
                self.output_parameters["average_readout_fidelity"].value,
                f"ReadoutClassification average_readout_fidelity for {label}",
                minimum=0.0,
                maximum=1.0,
            ),
            finite_value_error(
                self.output_parameters["readout_fidelity_0"].value,
                f"ReadoutClassification readout_fidelity_0 for {label}",
                minimum=0.0,
                maximum=1.0,
            ),
            finite_value_error(
                self.output_parameters["readout_fidelity_1"].value,
                f"ReadoutClassification readout_fidelity_1 for {label}",
                minimum=0.0,
                maximum=1.0,
            ),
        )
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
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
        readout_amp_param = self.input_parameters["readout_amplitude"]
        exp.params.readout_amplitude[label] = readout_amp_param.value
        result = exp.build_classifier(
            targets=label,
            save_dir=exp.classifier_dir,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            readout_duration=self.run_parameters["readout_duration"].get_value(),
        )
        self.save_calibration(backend)
        return RunResult(raw_result=result)
