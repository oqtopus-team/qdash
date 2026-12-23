"""Shared behavior of the calibration tasks that run on the ``laboneq`` backend.

Each task describes one native tune-up experiment: :meth:`LabOneQTask.experiment_request`
turns its run parameters (in QDash's canonical units) into the sweep LabOne Q takes (in SI
units) and its resolved inputs into temporary parameters of the quantum element, and the
backend builds the experiment with laboneq-applications, runs it, and returns an
:class:`~qdash_laboneq.backend.AcquisitionResult`. The task then analyzes the acquisition.

Provenance is kept on everything the task returns. The raw data's ``source_type`` is
``laboneq.<experiment>.<origin>``, the figure titles name an emulated origin, and an emulated
result carries a ``emulated_data`` warning, so data that were not measured are never mistaken
for a measurement. The complex result and its calibration traces are handed to QDash as
``PreFitRawData`` in :meth:`extract_raw_data`, before :meth:`postprocess`, so they are saved
even when the analysis or the figure fails. A result QDash should not store is rejected with
``validation_error``. A task never writes to the instruments or the QPU: accepted results are
exported only by the backend's exporter, and only when ``export_dir`` is configured.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    PostProcessResult,
    PreFitRawData,
    PreProcessResult,
    RunResult,
    TaskWarning,
)
from qdash.plugin_sdk.input_resolution import resolve_database_inputs
from qdash_laboneq.backend import AcquisitionResult, ExperimentRequest, LabOneQBackend
from qdash_laboneq.backend.mapping import PARAMETER_MAP

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_laboneq.analysis.fitting import FitResult
    from qdash_laboneq.backend.qpu import QuantumElementView

DEFAULT_COUNT: Final = 1024
_ORIGIN_LABELS: Final = {
    "hardware": "",
    "emulation_synthetic": " [emulation: synthetic data]",
    "emulation_replay": " [emulation: replayed data]",
}


class LabOneQTask(BaseTask):
    """Base class of the ``laboneq`` backend's tasks; registers no task itself.

    A subclass implements :meth:`experiment_request`, which validates its run parameters and
    inputs and returns its experiment request, and ``postprocess``, which analyzes the
    acquisition.
    """

    backend: str = "laboneq"
    name: str = ""

    @staticmethod
    def laboneq_backend(backend: BaseBackend) -> LabOneQBackend:
        """Return ``backend`` as the LabOne Q backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, LabOneQBackend):
            raise TypeError(f"LabOne Q tasks need a LabOneQBackend, got {type(backend).__name__}")
        return backend

    def experiment_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Return this task's experiment request for quantum element ``uid``.

        Raises:
            ValueError: If the run parameters or inputs do not make a valid experiment.

        """
        raise NotImplementedError

    @override
    def run_int(self, key: str) -> int:
        """Return run parameter ``key`` as a positive integer.

        Raises:
            ValueError: If the value is not a positive integral number.

        """
        value = self.run_parameters[key].value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or value != int(value)
            or value < 1
        ):
            raise ValueError(
                f"{self.name} run parameter {key!r} must be a positive integer: {value!r}"
            )
        return int(value)

    @override
    def run_float(self, key: str) -> float:
        """Return run parameter ``key`` as a finite float.

        Raises:
            ValueError: If the value is not a finite number.

        """
        value = self.run_parameters[key].value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(
                f"{self.name} run parameter {key!r} must be a finite number: {value!r}"
            )
        return float(value)

    @override
    def run_sweep(self, key: str) -> np.ndarray:
        """Return the points of sweep run parameter ``key``, strictly increasing.

        A sweep constructor (``np.linspace``, ``np.arange``) is expanded by the SDK; a ``list``
        value is taken as explicit points.

        Raises:
            TypeError: If the value is not a sweep.
            ValueError: If a point is not finite, there are fewer than two, or they do not
                increase.

        """
        model = self.run_parameters[key]
        if not isinstance(model.value, (list, tuple)):
            raise TypeError(f"{self.name} run parameter {key!r} must be a sweep: {model.value!r}")
        try:
            points = list(model.get_value())
        except (TypeError, ValueError) as e:
            raise ValueError(f"{self.name} run parameter {key!r} is not a sweep: {e}") from e
        if any(
            isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p)
            for p in points
        ):
            raise ValueError(f"{self.name} run parameter {key!r} must hold finite numbers")
        values = np.asarray(points, dtype=np.float64)
        if values.size < 2 or np.any(np.diff(values) <= 0):
            raise ValueError(
                f"{self.name} run parameter {key!r} needs at least two increasing points"
            )
        return values

    def temporary_parameters(self) -> dict[str, float]:
        """Return the native parameters the resolved inputs set for this experiment only.

        Raises:
            TypeError: If an input value is not a number.
            ValueError: If an input is not finite or not in its declared unit.

        """
        temporary: dict[str, float] = {}
        for key, model in self.input_parameters.items():
            mapping = PARAMETER_MAP.get(key)
            if mapping is None or model.value is None:
                continue
            if isinstance(model.value, bool) or not isinstance(model.value, (int, float)):
                raise TypeError(f"{self.name} input {key!r} is not a number: {model.value!r}")
            temporary[mapping.native_name] = mapping.to_native(model.value, model.unit)
        return temporary

    @staticmethod
    def native_or_baseline(
        temporary: dict[str, float], baseline: QuantumElementView, name: str
    ) -> float:
        """Return the temporary value of native parameter ``name``, else the baseline's.

        Raises:
            ValueError: If neither sets it.

        """
        if name in temporary:
            return temporary[name]
        value = baseline.number(name)
        if value is None:
            raise ValueError(f"Quantum element {baseline.uid} has no {name} to center the sweep on")
        return value

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Resolve the declared inputs from the qubit's stored calibration.

        The serialized QPU supplies every parameter; an input only overrides what it names, for
        this experiment.
        """
        declarations = type(self).input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.laboneq_backend(backend).calibration_data(qid)
            resolved = resolve_database_inputs(declarations, stored, self.input_parameters)
            # Keep what was stored before failing: QDash applies input overrides after a failed
            # preprocess, and they may supply only the missing inputs.
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    def _request(self, backend: BaseBackend, qid: str) -> tuple[LabOneQBackend, ExperimentRequest]:
        laboneq = self.laboneq_backend(backend)
        uid = laboneq.resolve_qubit(qid)
        return laboneq, self.experiment_request(uid, laboneq.baseline(uid))

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the qubit, the inputs, and the run parameters before the setup is claimed.

        Raises:
            LabOneQConfigError: If ``qid`` has no drivable quantum element.
            TypeError: If a run parameter or input has the wrong type.
            ValueError: If the run parameters or inputs do not make a valid experiment.

        """
        self._request(backend, qid)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        """Run this task's experiment on the quantum element of ``qid``."""
        laboneq, request = self._request(backend, qid)
        return RunResult(raw_result=laboneq.run_experiment(request))

    @staticmethod
    def acquisition(run_result: RunResult) -> AcquisitionResult:
        """Return the acquisition a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        result = run_result.raw_result
        if not isinstance(result, AcquisitionResult):
            raise TypeError(f"Expected an AcquisitionResult, got {type(result).__name__}")
        return result

    def sweep_axis(self) -> str:
        """The name the sweep is saved under, with its native unit."""
        raise NotImplementedError

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the complex result and its calibration traces, tagged with their origin."""
        result = self.acquisition(run_result)
        request = result.request
        source = f"{request.name}.{result.origin}"
        artifacts: list[Any] = [
            PreFitRawData(
                target=request.qubit,
                data=result.data,
                axes={self.sweep_axis(): np.asarray(request.sweep)},
                source_type=source,
            )
        ]
        if result.cal_traces:
            states = sorted(result.cal_traces)
            artifacts.append(
                PreFitRawData(
                    target=request.qubit,
                    data=np.asarray([result.cal_traces[s] for s in states], dtype=np.complex128),
                    axes={"cal_state_index": np.arange(len(states), dtype=np.float64)},
                    source_type=f"{request.name}.cal_traces[{','.join(states)}].{result.origin}",
                )
            )
        return artifacts

    @staticmethod
    def title(text: str, qid: str, result: AcquisitionResult) -> str:
        """Return a figure title naming the qubit and, when not measured, the data origin."""
        return f"{text} {qid} ({result.request.qubit}){_ORIGIN_LABELS[result.origin]}"

    @staticmethod
    def provenance_warnings(result: AcquisitionResult) -> list[TaskWarning]:
        """Return the warning every result from emulation carries."""
        if result.is_measured:
            return []
        source = (
            "a deterministic model of the qubit"
            if result.origin == "emulation_synthetic"
            else f"the recording {result.metadata.get('replay_recording')}"
        )
        return [
            TaskWarning(
                code="emulated_data",
                message=(
                    f"Not a measurement: the LabOne Q emulator ran the experiment and the "
                    f"values analyzed come from {source} (origin {result.origin})."
                ),
            )
        ]

    @override
    def accept(
        self, execution_id: str, result: AcquisitionResult, figure: FigureArtifact
    ) -> PostProcessResult:
        """Return the outputs written so far, with the figure and provenance warnings."""
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id),
            figures=[figure],
            warnings=self.provenance_warnings(result),
        )

    @override
    def reject(
        self,
        qid: str,
        reason: str,
        figure: FigureArtifact | Sequence[FigureArtifact],
        result: AcquisitionResult,
    ) -> PostProcessResult:
        """Return a result QDash saves the figures of but stores no output from."""
        return PostProcessResult(
            output_parameters={},
            figures=[figure] if isinstance(figure, FigureArtifact) else list(figure),
            validation_error=f"{self.name} rejected qid={qid}: {reason}",
            warnings=self.provenance_warnings(result),
        )

    def check_fit(self, fit: FitResult, shape_parameter: str) -> str | None:
        """Return why ``fit`` must not be stored, or ``None`` when it may.

        A fit is refused when its R² or ``shape_parameter`` is not finite, when R² is at or
        below ``r2_threshold``, or when it ended at the edge of its search range.
        """
        value = fit.params[shape_parameter]
        if not (math.isfinite(fit.r2) and math.isfinite(value)):
            return f"the fit returned non-finite values (R²={fit.r2}, {shape_parameter}={value})"
        if self.r2_is_lower_than_threshold(fit.r2):
            return f"R²={fit.r2:.3f} is at or below the threshold {self.r2_threshold}"
        if fit.at_bound:
            return f"the fitted {shape_parameter} lies at the edge of the sweep's search range"
        return None
