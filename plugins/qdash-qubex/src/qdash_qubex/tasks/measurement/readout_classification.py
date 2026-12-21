import os
import tempfile
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import numpy.typing as npt
import plotly.graph_objs as go
from qubex.experiment.experiment_constants import CALIBRATION_SHOTS
from qubex.measurement.measurement_defaults import DEFAULT_INTERVAL
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterModel,
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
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
    QubitGroupResults,
    per_qubit_postprocess,
)
from qdash_qubex.tasks._runtime.figures import build_figures
from qdash_qubex.tasks._runtime.raw_data import (
    extract_qubex_raw_data,
    extract_state_classifier_raw_data,
)
from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    first_validation_error,
)
from qdash_qubex.tasks.base import QubexTask, readout_duration_run_parameter

_CLASSIFIER_KEYS = ("classifiers", "readout_fidelities", "average_readout_fidelity", "data")


def state_data(result: Any, label: str) -> Mapping[Any, Any]:
    """``label``'s measured IQ data by prepared state, from either Qubex result shape.

    ``build_classifier`` nests one target's data as ``data[label][label][state]``
    when it trains targets one by one, and as ``data[label][state]`` when it
    trains them together (``simultaneous=True``).
    """
    entry = result["data"][label]
    nested = entry.get(label) if isinstance(entry, Mapping) else None
    return nested if isinstance(nested, Mapping) else entry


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
    input_spec: ClassVar[dict[str, InputParameterSpec]] = inputs(
        params.control_frequency.required(fallback_parameter_names=("qubit_frequency",)),
        params.drag_hpi_amplitude,
        params.drag_hpi_duration.required(parameter_aliases=("drag_hpi_length",)),
        params.drag_hpi_beta,
        params.readout_amplitude,
        params.readout_frequency.required(fallback_parameter_names=("resonator_frequency",)),
    )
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
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = outputs(
        params.average_readout_fidelity,
        params.readout_fidelity_0,
        params.readout_fidelity_1,
    )

    def plot_section_from_result(
        self, backend: QubexBackend, result: dict[str, Any], qid: str, bins: int = 60
    ) -> go.Figure:
        self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        clf = result["classifiers"][label]
        states = state_data(result, label)
        z0 = states[0]
        z1 = states[1]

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
    @per_qubit_postprocess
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

        def make_figures() -> list[go.Figure]:
            prep0_fig = result.figures[f"{label}_prepared_0"].update_layout(
                title=f"State Classification: {label} (prep 0)"
            )
            prep1_fig = result.figures[f"{label}_prepared_1"].update_layout(
                title=f"State Classification: {label} (prep 1)"
            )
            return [self.plot_section_from_result(backend, result, qid), prep0_fig, prep1_fig]

        figures, warnings = build_figures(make_figures, task_name=self.name, qid=qid)
        return PostProcessResult(
            output_parameters=output_parameters,
            figures=figures,
            validation_error=validation_error,
            warnings=warnings,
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

    @cached_property
    def batch_runner(self) -> OneQubitBatchRunner:
        """Runs ``batch_run``, one classifier measurement per group; ``run`` reports no R²."""
        return OneQubitBatchRunner(
            self,
            measure_group=self._measure_group,
            reports_r2=False,
            missing_result=self._missing_result,
            persist_qubit_result=self._persist_qubit_result,
        )

    def _measure_group(self, backend: QubexBackend, qids: list[str]) -> dict[str, Any]:
        """Train every group qubit's classifier from one simultaneous measurement."""
        exp = self.get_experiment(backend)
        labels = self.batch_runner.apply_input_amplitudes(backend, qids, ("readout_amplitude",))
        result = exp.build_classifier(
            targets=labels,
            # Each accepted qubit's classifier is saved on its own afterwards, so a
            # failed save fails that qubit instead of the measured group.
            save_classifier=False,
            n_shots=self.run_parameters["shots"].get_value(),
            shot_interval=self.run_parameters["interval"].get_value(),
            readout_duration=self.run_parameters["readout_duration"].get_value(),
            # Without it Qubex measures the targets one after another.
            simultaneous=True,
        )
        return dict.fromkeys(qids, result)

    def _persist_qubit_result(self, backend: QubexBackend, qid: str, result: Any) -> None:
        """Save the qubit's classifier where ``run``'s ``build_classifier`` saves it."""
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        path = Path(exp.classifier_dir) / exp.chip_id / f"{label}.pkl"
        path.parent.mkdir(parents=True, exist_ok=True)
        # Written beside the classifier and swapped in whole, so a failed or
        # interrupted write never leaves a truncated classifier in its place.
        descriptor, temporary = tempfile.mkstemp(
            prefix=".partial-", suffix=f".{path.name}", dir=path.parent
        )
        os.close(descriptor)
        partial = Path(temporary)
        try:
            result["classifiers"][label].save(partial)
            partial.replace(path)  # an atomic rename within the directory
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    def _missing_result(self, backend: QubexBackend, qid: str, result: Any) -> str | None:
        """A qubit fails when Qubex left it out of any part of the classifier result."""
        label = self.get_qubit_label(backend, qid)
        for key in _CLASSIFIER_KEYS:
            part = result[key]
            if not isinstance(part, Mapping) or label not in part:
                return f"Qubex returned no {key} for {label}"
        return None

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
        """Each qid's measured data and a snapshot of its own classifier only."""
        batch = run_result.raw_result
        if not isinstance(batch, QubitGroupResults):
            return super().extract_batch_raw_data(backend, run_result, qids)
        raw: dict[str, list[Any]] = {}
        for qid in qids:
            result = batch.results.get(qid)
            label = batch.labels.get(qid)
            if result is None or label is None:
                raw[qid] = []
                continue
            own = {key: {label: result[key][label]} for key in _CLASSIFIER_KEYS}
            raw[qid] = [
                *extract_qubex_raw_data(own),
                *extract_state_classifier_raw_data(own),
            ]
        return raw
