"""Shared behavior of the calibration tasks that run on the ``laboneq`` backend.

Each task describes one native tune-up experiment: :meth:`LabOneQTask.build_request`
turns its run parameters (in QDash's canonical units) into the sweep LabOne Q takes (in SI
units) and its resolved inputs into temporary parameters of the quantum element, and the
task's ``run`` hands that request to the backend, which builds the experiment with
laboneq-applications, runs it, and returns an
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

from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Final

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    PostProcessResult,
    PreFitRawData,
    RunResult,
    TaskWarning,
    r2_quality_metrics,
)
from qdash_laboneq.backend import AcquisitionResult, ExperimentRequest, LabOneQBackend
from qdash_laboneq.backend.mapping import PARAMETER_MAP

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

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

    A subclass implements :meth:`build_request`, which validates its run parameters and
    inputs and returns its experiment request, ``run``, which runs that request through
    :meth:`LabOneQBackend.run_experiment`, and ``postprocess``, which analyzes the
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

    @abstractmethod
    def build_request(self, uid: str, baseline: QuantumElementView) -> ExperimentRequest:
        """Return this task's experiment request for quantum element ``uid``.

        It only validates and builds: it never connects to the setup, because ``prepare_run``
        calls it to fail an invalid run before the setup is claimed.

        Raises:
            ValueError: If the run parameters or inputs do not make a valid experiment.

        """

    def run_count(self, key: str) -> int:
        """Return run parameter ``key`` as a positive integer, such as an average count.

        Raises:
            TypeError: If the value is not a number.
            ValueError: If the value is not a positive integral number.

        """
        return self.positive_count(key, self.run_int(key))

    def positive_count(self, key: str, value: int) -> int:
        """Return ``value``, read from run parameter ``key``, checked to be positive.

        Raises:
            ValueError: If the value is below one.

        """
        if value < 1:
            raise ValueError(
                f"{self.name} run parameter {key!r} must be a positive integer: {value}"
            )
        return value

    def run_increasing_sweep(self, key: str) -> np.ndarray:
        """Return the points of sweep run parameter ``key`` as an array, strictly increasing.

        Raises:
            TypeError: If the value is not a sweep of numbers.
            ValueError: If a point is not finite, there are fewer than two, or they do not
                increase.

        """
        return self.increasing_points(key, self.run_sweep(key))

    def increasing_points(self, key: str, points: Sequence[float]) -> np.ndarray:
        """Return ``points``, read from sweep run parameter ``key``, as an increasing array.

        Raises:
            ValueError: If there are fewer than two points or they do not increase.

        """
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
            value = None if mapping is None else self.input_float(key)
            if mapping is None or value is None:
                continue
            temporary[mapping.native_name] = mapping.to_native(value, model.unit)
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

    def _request(self, backend: BaseBackend, qid: str) -> tuple[LabOneQBackend, ExperimentRequest]:
        laboneq = self.laboneq_backend(backend)
        uid = laboneq.resolve_qubit(qid)
        return laboneq, self.build_request(uid, laboneq.baseline(uid))

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the qubit, the inputs, and the run parameters before the setup is claimed.

        Raises:
            LabOneQConfigError: If ``qid`` has no drivable quantum element.
            TypeError: If a run parameter or input has the wrong type.
            ValueError: If the run parameters or inputs do not make a valid experiment.

        """
        self._request(backend, qid)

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
    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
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

    def accept_fit(
        self,
        result: AcquisitionResult,
        figure: FigureArtifact,
        fit: FitResult,
        outputs: Mapping[str, float | tuple[float, float | None]],
    ) -> PostProcessResult:
        """Return ``outputs`` with the figure, the fit's R², and the provenance warnings."""
        return self.accept(
            outputs=outputs,
            figures=[figure],
            warnings=self.provenance_warnings(result),
            quality_metrics=fit_metrics(fit),
        )

    def reject_fit(
        self,
        qid: str,
        reason: str,
        figure: FigureArtifact,
        result: AcquisitionResult,
        fit: FitResult | None,
    ) -> PostProcessResult:
        """Return a result QDash saves the figure, raw data, and fit R² of but no output from."""
        return self.reject(
            f"{self.name} rejected qid={qid}: {reason}",
            figures=[figure],
            warnings=self.provenance_warnings(result),
            quality_metrics=fit_metrics(fit),
        )

    def check_fit(self, fit: FitResult, shape_parameter: str) -> str | None:
        """Return why ``fit`` must not be stored, or ``None`` when it may.

        See :meth:`~qdash.plugin_sdk.BaseTask.check_fit_quality`, applied to the fit's R²,
        its ``shape_parameter``, and whether it ended at the edge of its search range.
        """
        return self.check_fit_quality(
            r2=fit.r2,
            value=fit.params[shape_parameter],
            parameter_name=shape_parameter,
            at_bound=fit.at_bound,
        )


def fit_metrics(fit: FitResult | None) -> dict[str, float]:
    """Return the fit's R² as a quality metric, or nothing when there is no finite R²."""
    return r2_quality_metrics(None if fit is None else fit.r2)
