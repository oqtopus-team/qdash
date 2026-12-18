"""Shared behavior of the calibration tasks that run on the ``qm`` backend.

A task describes one experiment (:mod:`qdash_qm.experiments`) for the QuAM qubit of its qid,
the backend runs it as a native QUA program under the cluster lock, and the task fits the
averaged IQ data with :mod:`qdash_qm.fitting`. The data are handed to QDash as
``PreFitRawData`` in :meth:`QMTask.extract_raw_data`, before :meth:`postprocess`, so they are
saved even when the analysis or the figure fails.

A result QDash should not store is rejected with ``validation_error``: data that are not
finite, a fit below ``r2_threshold``, or a fit that ended at the edge of its search range.
The figure is still saved for inspection.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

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
)
from qdash_qm.backend import QMBackend
from qdash_qm.experiments import Experiment, ExperimentResult

if TYPE_CHECKING:
    from qdash_qm.fitting import FitResult

_SWEEP_POINTS_FOR_FIT_CURVE = 400


def _json_numbers(values: np.ndarray) -> list[float | None]:
    """Return ``values`` as JSON numbers, with NaN and infinity as ``null``."""
    return [float(v) if math.isfinite(v) else None for v in np.ravel(values).astype(float)]


def fit_figure(
    *,
    title: str,
    x: np.ndarray,
    y: np.ndarray,
    x_title: str,
    y_title: str,
    fit: FitResult | None = None,
    x_scale: float = 1.0,
    marker: float | None = None,
    marker_label: str = "",
) -> FigureArtifact:
    """Return a Plotly JSON figure of the data and, when there is one, the fitted curve.

    ``x`` is in the experiment's units; ``x_scale`` converts it for display, and ``marker``
    is a vertical line at a display-unit value. No Plotly or image renderer is needed.
    """
    x_display = np.asarray(x, dtype=float) * x_scale
    traces: list[dict[str, Any]] = [
        {
            "type": "scatter",
            "mode": "markers",
            "name": "data",
            "x": _json_numbers(x_display),
            "y": _json_numbers(np.asarray(y, dtype=float)),
        }
    ]
    if fit is not None and fit.model is not None:
        dense = np.linspace(float(np.min(x)), float(np.max(x)), _SWEEP_POINTS_FOR_FIT_CURVE)
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": f"fit (R²={fit.r2:.3f})",
                "x": _json_numbers(dense * x_scale),
                "y": _json_numbers(fit.model(dense)),
            }
        )
    layout: dict[str, Any] = {
        "title": {"text": title},
        "xaxis": {"title": {"text": x_title}},
        "yaxis": {"title": {"text": y_title}},
    }
    if marker is not None and math.isfinite(marker):
        layout["shapes"] = [
            {
                "type": "line",
                "xref": "x",
                "yref": "paper",
                "x0": marker,
                "x1": marker,
                "y0": 0,
                "y1": 1,
                "line": {"dash": "dash"},
            }
        ]
        layout["annotations"] = [
            {
                "x": marker,
                "y": 1,
                "xref": "x",
                "yref": "paper",
                "text": marker_label,
                "showarrow": False,
                "yanchor": "bottom",
            }
        ]
    # The constructor, not the newer from_plotly_json helper, keeps SDK contract 1.0.0.
    return FigureArtifact(plotly_json={"data": traces, "layout": layout})


class QMTask(BaseTask):
    """Base class of the ``qm`` backend's tasks; registers no task itself."""

    backend: str = "qm"
    name: str = ""

    @staticmethod
    def qm_backend(backend: BaseBackend) -> QMBackend:
        """Return ``backend`` as the QM backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, QMBackend):
            raise TypeError(f"QM tasks need a QMBackend, got {type(backend).__name__}")
        return backend

    def build_experiment(self, qubit: str) -> Experiment:
        """Return the experiment this task runs on QuAM qubit ``qubit``."""
        raise NotImplementedError

    def run_int(self, key: str) -> int:
        """Return run parameter ``key`` as an integer.

        Raises:
            ValueError: If the value is not an integral number.

        """
        value = self.run_parameters[key].value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
            raise ValueError(f"{self.name} run parameter {key!r} must be an integer: {value!r}")
        return int(value)

    def run_sweep(self, key: str) -> tuple[int, ...]:
        """Return the integer points of sweep run parameter ``key``.

        A ``[start, stop, step]`` triple (``np.arange``) is expanded with ``stop`` excluded;
        a ``list`` value is taken as explicit points.

        Raises:
            TypeError: If the value is not a list or tuple.
            ValueError: If the sweep is not integral or a triple has a zero step.

        """
        model = self.run_parameters[key]
        value = model.value
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"{self.name} run parameter {key!r} must be a sweep: {value!r}")
        if model.value_type == "list":
            points = list(value)
        else:
            if len(value) != 3 or value[2] == 0:
                raise ValueError(
                    f"{self.name} run parameter {key!r} must be [start, stop, step]: {value!r}"
                )
            points = np.arange(value[0], value[1], value[2]).tolist()
        if any(isinstance(p, bool) or p != int(p) for p in points):
            raise ValueError(f"{self.name} run parameter {key!r} must hold integers")
        return tuple(int(p) for p in points)

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Nothing to resolve: the QuAM state supplies the pulses and frequencies."""
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the qubit and the run parameters before the cluster is claimed.

        Raises:
            QuamStateError: If ``qid`` has no QuAM qubit with ``xy`` and ``resonator``.
            ValueError: If the run parameters do not make a valid experiment.

        """
        self.build_experiment(self.qm_backend(backend).resolve_qubit(qid))

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        """Run this task's experiment on the QuAM qubit of ``qid``."""
        qm_backend = self.qm_backend(backend)
        experiment = self.build_experiment(qm_backend.resolve_qubit(qid))
        return RunResult(raw_result=qm_backend.run_experiment(experiment))

    @staticmethod
    def experiment_result(run_result: RunResult) -> ExperimentResult:
        """Return the experiment result a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        result = run_result.raw_result
        if not isinstance(result, ExperimentResult):
            raise TypeError(f"Expected an ExperimentResult, got {type(result).__name__}")
        return result

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the averaged complex IQ and its sweep axes, saved before postprocessing."""
        result = self.experiment_result(run_result)
        return [
            PreFitRawData(
                target=result.experiment.qubit,
                data=np.array(result.iq),
                axes={name: np.array(values) for name, values in result.axes.items()},
                source_type=f"qm.qua.{result.experiment.kind}",
            )
        ]

    def reject(self, qid: str, reason: str, figure: FigureArtifact) -> PostProcessResult:
        """Return a result QDash saves the figure of but stores no output from."""
        return PostProcessResult(
            output_parameters={},
            figures=[figure],
            validation_error=f"{self.name} rejected qid={qid}: {reason}",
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
