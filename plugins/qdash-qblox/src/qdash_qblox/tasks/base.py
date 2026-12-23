"""Shared behavior of the calibration tasks that run on the ``qblox`` backend.

Each task owns its experiment: its module defines the native Qblox Scheduler schedule
builder, and the task's ``run`` hands the backend a
:class:`~qdash_qblox.backend.ScheduleRequest` carrying that builder, the device element of
the qid, the sweep axis, the run settings, and the calibration inputs it used. The backend
runs every request the same way and returns a :class:`~qdash_qblox.backend.MeasurementResult`.
The builders import ``qblox_scheduler`` only when called, so importing a task module never
needs the ``backend`` extra.

The same schedule and the same analysis serve both modes. What differs is where the data come
from, and the task says so: a replayed result is saved with a ``:replay`` source type, its
figures are titled ``[REPLAY]``, and it carries a ``replay_data`` warning naming the dataset.

The averaged signal is handed to QDash as ``PreFitRawData`` in
:meth:`QbloxTask.extract_raw_data`, before :meth:`postprocess`, so it is saved even when the
analysis fails. A result QDash should not store is rejected with ``validation_error``: data
that are not finite, a fit below ``r2_threshold``, or a fit at the edge of its search range.
The figure is still saved for inspection.
"""

from __future__ import annotations

import math
from itertools import pairwise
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
from qdash_qblox.backend import MeasurementResult, QbloxBackend, ScheduleRequest
from qdash_qblox.tasks.provenance import ProvenanceArtifact

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_qblox.analysis.fitting import FitResult
    from qdash_qblox.backend import NativeConfig

# The Qblox sequencers run on a 1 ns grid, and an idle time must be a multiple of 4 ns.
TIME_GRID_NS: Final = 4
MIN_DELAY_NS: Final = 4
# Pulse amplitudes are a fraction of the output's full scale.
MAX_AMPLITUDE: Final = 1.0
_HZ_PER_GHZ: Final = 1e9
_NS_PER_S: Final = 1e9
_UNIFORM_RTOL: Final = 1e-9


def check_count(name: str, value: int) -> int:
    """Return ``value`` if it is a positive integer.

    Raises:
        ValueError: Otherwise.

    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return value


def check_uniform_sweep(name: str, values: Sequence[float]) -> tuple[float, ...]:
    """Return ``values`` if they are at least two finite, strictly increasing, evenly spaced points.

    The schedules sweep with a Qblox ``linspace`` loop, so the points must be what
    ``np.linspace(first, last, len)`` gives.

    Raises:
        ValueError: Otherwise.

    """
    points = tuple(float(v) for v in values)
    if len(points) < 2:
        raise ValueError(f"{name} needs at least two points")
    if not all(math.isfinite(v) for v in points):
        raise ValueError(f"{name} must hold finite numbers")
    if any(b <= a for a, b in pairwise(points)):
        raise ValueError(f"{name} must be strictly increasing")
    expected = np.linspace(points[0], points[-1], len(points))
    span = points[-1] - points[0]
    if not np.allclose(points, expected, rtol=0.0, atol=span * _UNIFORM_RTOL):
        raise ValueError(f"{name} must be evenly spaced")
    return points


def check_delays_ns(name: str, values: Sequence[int]) -> tuple[int, ...]:
    """Return ``values`` if they are evenly spaced delays on the 4 ns grid, from 4 ns up.

    Raises:
        ValueError: Otherwise.

    """
    delays = tuple(int(v) for v in values)
    check_uniform_sweep(name, delays)
    if delays[0] < MIN_DELAY_NS or any(d % TIME_GRID_NS for d in delays):
        raise ValueError(
            f"{name} must be multiples of {TIME_GRID_NS} ns of at least {MIN_DELAY_NS} ns"
        )
    return delays


def check_amplitudes(name: str, values: Sequence[float]) -> tuple[float, ...]:
    """Return ``values`` if every amplitude stays within the output's full scale.

    Raises:
        ValueError: If a value is not finite or its magnitude exceeds 1.

    """
    amplitudes = tuple(float(v) for v in values)
    if not all(math.isfinite(v) for v in amplitudes):
        raise ValueError(f"{name} must be finite")
    if any(abs(v) > MAX_AMPLITUDE for v in amplitudes):
        raise ValueError(f"{name} must stay within ±{MAX_AMPLITUDE} of the output's full scale")
    return amplitudes


class QbloxTask(BaseTask):
    """Base class of the ``qblox`` backend's tasks; registers no task itself.

    A subclass implements :meth:`schedule_request`, which validates its run parameters and
    inputs against the native configuration and returns the request its own schedule
    builder serves, and :meth:`postprocess`.
    """

    backend: str = "qblox"
    name: str = ""

    @staticmethod
    def qblox_backend(backend: BaseBackend) -> QbloxBackend:
        """Return ``backend`` as the Qblox backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, QbloxBackend):
            raise TypeError(f"Qblox tasks need a QbloxBackend, got {type(backend).__name__}")
        return backend

    def schedule_request(self, element: str, config: NativeConfig) -> ScheduleRequest:
        """Return this task's schedule request for device element ``element``.

        Raises:
            ValueError: If the run parameters or inputs do not make a valid schedule.

        """
        raise NotImplementedError

    @override
    def run_int(self, key: str) -> int:
        """Return run parameter ``key`` as an integer.

        Raises:
            ValueError: If the value is not an integral number.

        """
        value = self.run_parameters[key].value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
            raise ValueError(f"{self.name} run parameter {key!r} must be an integer: {value!r}")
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

    def run_float_sweep(self, key: str) -> tuple[float, ...]:
        """Return the points of float sweep run parameter ``key``.

        A sweep constructor (``np.linspace``, ``np.arange``) is expanded by the SDK; a
        ``list`` value is taken as explicit points.

        Raises:
            TypeError: If the value is not a sweep.
            ValueError: If a point is not a finite number.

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
        return tuple(float(p) for p in points)

    @override
    def run_int_sweep(self, key: str) -> tuple[int, ...]:
        """Return the integer points of sweep run parameter ``key``.

        Raises:
            TypeError: If the value is not a sweep.
            ValueError: If a point is not an integer.

        """
        points = self.run_float_sweep(key)
        if any(p != int(p) for p in points):
            raise ValueError(f"{self.name} run parameter {key!r} must hold integers")
        return tuple(int(p) for p in points)

    def input_value(self, key: str) -> float | None:
        """Return resolved input ``key`` in its declared unit, or ``None`` when it is not set.

        Raises:
            TypeError: If the value is not a number.
            ValueError: If the value is not finite.

        """
        value = self.input_parameters[key].value
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{self.name} input {key!r} is not a number: {value!r}")
        if not math.isfinite(value):
            raise ValueError(f"{self.name} input {key!r} is not finite: {value!r}")
        return float(value)

    def input_hz(self, key: str) -> float | None:
        """Return frequency input ``key``, declared in GHz, in Hz, or ``None`` when not set.

        ``None`` lets the schedule use the device element's clock; a supplied value must be a
        positive frequency, so a ``0`` is refused rather than mistaken for "not set".

        Raises:
            ValueError: If the supplied frequency is not positive.

        """
        value = self.input_value(key)
        if value is None:
            return None
        if value <= 0:
            raise ValueError(f"{self.name} input {key!r} must be a positive frequency: {value!r}")
        return value * _HZ_PER_GHZ

    def frequency_hz(self, key: str, config: NativeConfig, element: str, clock: str) -> float:
        """Return frequency input ``key`` in Hz, or the element's ``clock`` when it is not set."""
        value = self.input_hz(key)
        return self.element_hz(config, element, clock) if value is None else value

    @staticmethod
    def element_hz(config: NativeConfig, element: str, clock: str) -> float:
        """Return the ``clock_freqs.<clock>`` frequency of ``element``, in Hz.

        Raises:
            ValueError: If the quantum device holds no finite frequency there.

        """
        value = config.element_number(element, f"clock_freqs.{clock}")
        if value is None or value <= 0:
            raise ValueError(f"Device element {element!r} has no clock_freqs.{clock} frequency")
        return value

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Resolve the declared inputs from the qubit's stored calibration.

        The quantum device supplies the pulses and wiring; an input only overrides what it
        names.
        """
        declarations = type(self).input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.qblox_backend(backend).calibration_data(qid)
            resolved = resolve_database_inputs(declarations, stored, self.input_parameters)
            # Keep what was stored before failing: QDash applies input overrides after a failed
            # preprocess, and they may supply only the missing inputs.
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the element, the inputs, and the run parameters before anything is claimed.

        Raises:
            NativeConfigError: If ``qid`` maps to no element, or the element fails the
                preflight.
            TypeError: If a run parameter or input has the wrong type.
            ValueError: If the run parameters or inputs do not make a valid schedule.

        """
        qblox = self.qblox_backend(backend)
        self.schedule_request(qblox.resolve_element(qid), qblox.native_config)

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        """Run this task's schedule on the device element of ``qid``."""
        qblox = self.qblox_backend(backend)
        request = self.schedule_request(qblox.resolve_element(qid), qblox.native_config)
        return RunResult(raw_result=qblox.run_schedule(request))

    @staticmethod
    def measurement(run_result: RunResult) -> MeasurementResult:
        """Return the measurement a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        result = run_result.raw_result
        if not isinstance(result, MeasurementResult):
            raise TypeError(f"Expected a MeasurementResult, got {type(result).__name__}")
        return result

    def raw_axes(self, result: MeasurementResult) -> dict[str, np.ndarray]:
        """Return the sweep axes saved with the raw data; a task may add derived ones."""
        return {name: np.array(values) for name, values in result.request.axes.items()}

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the averaged complex signal and its axes, labeled live or replay.

        A JSON provenance record goes with it, so the replay digest, the recorded inputs, and
        the execution metadata are kept even when the analysis later fails.
        """
        result = self.measurement(run_result)
        return [
            PreFitRawData(
                target=result.request.element,
                data=result.signal,
                axes=self.raw_axes(result),
                source_type=f"{result.request.name}:{result.origin}",
            ),
            ProvenanceArtifact.of(result),
        ]

    @staticmethod
    def title(result: MeasurementResult, text: str) -> str:
        """Return a figure title, marked ``[REPLAY]`` for replayed data."""
        return f"[REPLAY] {text}" if result.is_replay else text

    @staticmethod
    def origin_warnings(result: MeasurementResult) -> list[TaskWarning]:
        """Return the warnings that mark a replayed result as replay, never as a measurement."""
        if not result.is_replay:
            return []
        provenance = result.provenance
        executed = (
            "after running the schedule on a dummy Cluster"
            if provenance.get("schedule_executed")
            else "without executing the schedule"
        )
        warnings = [
            TaskWarning(
                code="replay_data",
                message=(
                    f"Dummy mode: these data were replayed from "
                    f"{provenance.get('replay_dataset')} ({provenance.get('replay_origin')}, "
                    f"sha256 {str(provenance.get('replay_sha256'))[:12]}) {executed}; they are "
                    "not a physical measurement."
                ),
            )
        ]
        differing = provenance.get("replay_inputs_differ") or []
        if differing:
            warnings.append(
                TaskWarning(
                    code="replay_inputs_differ",
                    message=(
                        "The replay dataset was recorded at other calibration inputs ("
                        f"{', '.join(differing)}) than this run used; replayed data do not "
                        "respond to them."
                    ),
                )
            )
        return warnings

    @override
    def accept(
        self, execution_id: str, result: MeasurementResult, figures: list[FigureArtifact]
    ) -> PostProcessResult:
        """Return the outputs set on this task, with the figures and origin warnings."""
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id),
            figures=list(figures),
            warnings=self.origin_warnings(result),
        )

    @override
    def reject(
        self,
        qid: str,
        reason: str,
        result: MeasurementResult,
        figure: FigureArtifact | Sequence[FigureArtifact],
    ) -> PostProcessResult:
        """Return a result QDash saves the figures of but stores no output from."""
        return PostProcessResult(
            output_parameters={},
            figures=[figure] if isinstance(figure, FigureArtifact) else list(figure),
            validation_error=f"{self.name} rejected qid={qid}: {reason}",
            warnings=self.origin_warnings(result),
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

    @staticmethod
    def seconds(delays_ns: Sequence[int]) -> np.ndarray:
        """Return ``delays_ns`` in seconds, as the schedules take them."""
        return np.asarray(delays_ns, dtype=np.float64) / _NS_PER_S


__all__ = [
    "MAX_AMPLITUDE",
    "MIN_DELAY_NS",
    "TIME_GRID_NS",
    "QbloxTask",
    "check_amplitudes",
    "check_count",
    "check_delays_ns",
    "check_uniform_sweep",
]
