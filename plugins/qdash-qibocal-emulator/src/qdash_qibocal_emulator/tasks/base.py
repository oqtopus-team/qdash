"""Shared behavior of the calibration tasks that run on the ``qibocal_emulator`` backend.

A task resolves its ``input_spec`` from the QDash calibration database in ``resolve_inputs``,
checks its run parameters and builds its :class:`ProtocolRequest` in ``build_request``,
applies the resolved values to the Qibolab platform just before it runs, runs one
Qibocal protocol, and turns the protocol's fit into QDash outputs in QDash units.
"""

from __future__ import annotations

import math
from abc import abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar

import numpy as np
import plotly.graph_objects as go
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    PreFitRawData,
    RunResult,
)
from qdash.plugin_sdk.input_resolution import resolve_database_inputs
from qdash_qibocal_emulator.backend import ProtocolOutput, QibocalEmulatorBackend, QubitTarget
from qdash_qibocal_emulator.units import QIBOLAB_CONVERTERS, ghz_range_to_hz, mhz_to_hz

# Qibocal sweeps take [start, stop, step]; np.linspace and np.logspace end with a count.
BOUNDED_SWEEP_VALUE_TYPES = frozenset({"np.arange", "range"})


def qubit_entry(mapping: Mapping[Any, Any], target: QubitTarget) -> Any:
    """Return ``mapping[target]``, also trying the target as ``str`` or ``int``.

    Qibocal keys results by Qibolab qubit name, which a platform may spell as an int
    or a string.

    Raises:
        KeyError: If no spelling of ``target`` is present.

    """
    candidates: list[Any] = [target, str(target)]
    if isinstance(target, str) and target.isdigit():
        candidates.append(int(target))
    for candidate in candidates:
        if candidate in mapping:
            return mapping[candidate]
    raise KeyError(target)


def fitted_entry(results: Any, target: QubitTarget) -> Any:
    """Return Qibocal's ``fitted_parameters`` for ``target``, or ``None`` without a fit.

    Fit curves are optional decoration, so a results object without a mapping of fitted
    parameters (a protocol that does not record them, or ``None`` after a failed fit) only
    drops the curve instead of failing postprocessing.
    """
    # Qibocal results are protocol-specific dataclasses; not every one records fits.
    fitted = getattr(results, "fitted_parameters", None)
    if not isinstance(fitted, Mapping):
        return None
    try:
        return qubit_entry(fitted, target)
    except KeyError:
        return None


def frequency_sweep(
    frequency_range: tuple[float, float, float] | None, width_mhz: float, step_mhz: float
) -> tuple[Any, ...]:
    """Return a Qibocal ``frequency`` range in Hz from QDash run parameters.

    An explicit ``(start, stop, step)`` range in GHz sweeps those absolute frequencies;
    without one, the sweep is centered on the platform's current frequency.
    """
    if frequency_range is not None:
        return ghz_range_to_hz(frequency_range)
    return ("center", mhz_to_hz(width_mhz), mhz_to_hz(step_mhz))


def signal_figure(
    *,
    title: str,
    x: Sequence[float] | np.ndarray,
    y: Sequence[float] | np.ndarray,
    x_title: str,
    y_title: str,
    marker_x: float | None = None,
    marker_label: str = "",
    fit_x: Sequence[float] | np.ndarray | None = None,
    fit_y: Sequence[float] | np.ndarray | None = None,
) -> go.Figure:
    """Plot a measured signal, an optional fit, and an optional vertical marker."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=list(x), y=list(y), mode="lines+markers", name="signal"))
    if fit_x is not None and fit_y is not None:
        fig.add_trace(go.Scatter(x=list(fit_x), y=list(fit_y), mode="lines", name="fit"))
    if marker_x is not None and math.isfinite(marker_x):
        fig.add_vline(x=marker_x, line_dash="dash", annotation_text=marker_label)
    fig.update_layout(
        title=title, xaxis_title=x_title, yaxis_title=y_title, template="plotly_white"
    )
    return fig


def iq_magnitude(i: Any, q: Any) -> np.ndarray:
    """Return the magnitude of IQ samples."""
    return np.hypot(np.asarray(i, dtype=float), np.asarray(q, dtype=float))


def iq_complex(i: Any, q: Any) -> np.ndarray:
    """Return IQ samples as complex values ``I + iQ``."""
    return np.asarray(i, dtype=float) + 1j * np.asarray(q, dtype=float)


def polar_complex(magnitude: Any, phase: Any) -> np.ndarray:
    """Return a Qibocal magnitude and phase (radians) as complex values ``I + iQ``.

    Qibocal 0.2.x measures the phase from the Q axis (``qibocal.result.phase`` is
    ``arctan2(I, Q)``), so ``I = magnitude * sin(phase)`` and ``Q = magnitude * cos(phase)``.
    ``magnitude * exp(1j * phase)`` would swap I and Q.
    """
    radius = np.asarray(magnitude, dtype=float)
    angle = np.asarray(phase, dtype=float)
    return radius * (np.sin(angle) + 1j * np.cos(angle))


@dataclass(frozen=True)
class ProtocolRequest:
    """One Qibocal protocol run: the protocol's name and the parameters it takes.

    Attributes:
        protocol: The Qibocal protocol to run.
        parameters: The protocol parameters, in Qibocal's units; kept as a read-only copy.

    """

    protocol: str
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Keep a read-only copy so a request cannot change after it was checked."""
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


def sweep_bounds(
    task_name: str, key: str, value: Any, value_type: object
) -> tuple[float, float, float] | None:
    """Return the ``(start, stop, step)`` of a Qibocal sweep, or ``None`` when it is blank.

    Qibocal builds the sweep from ``[start, stop, step]``, so only the ``np.arange`` and
    ``range`` constructors are accepted: the third value of ``np.linspace`` or
    ``np.logspace`` is a point count, not a step.

    Raises:
        ValueError: If the sweep constructor is not ``np.arange`` or ``range``, there are
            not three bounds, a bound is a bool or not a finite number, or the step is
            not positive.

    """
    if value is None:
        return None
    if value_type not in BOUNDED_SWEEP_VALUE_TYPES:
        raise ValueError(
            f"{task_name} run parameter {key!r} needs a [start, stop, step] sweep "
            f"(np.arange or range), got {value_type!r}"
        )
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 3:
        raise ValueError(f"{task_name} run parameter {key!r} needs [start, stop, step]")
    if any(isinstance(bound, (bool, np.bool_)) for bound in value):
        raise ValueError(f"{task_name} run parameter {key!r} has a boolean bound: {value!r}")
    start, stop, step = (finite_or_none(bound) for bound in value)
    if start is None or stop is None or step is None:
        raise ValueError(f"{task_name} run parameter {key!r} has a non-finite bound: {value!r}")
    if step <= 0:
        raise ValueError(f"{task_name} run parameter {key!r} needs a positive step: {value!r}")
    return start, stop, step


class QibocalEmulatorTask(BaseTask):
    """Base class of the ``qibocal_emulator`` backend's tasks; registers no task itself.

    A subclass implements :meth:`build_request`, which checks its run parameters and returns
    the :class:`ProtocolRequest` of its :attr:`protocol`, ``run``, which runs that request
    through :meth:`run_protocol`, and ``postprocess``.
    """

    backend: str = "qibocal_emulator"
    name: str = ""
    # Qibocal protocol each concrete task runs.
    protocol: ClassVar[str] = ""

    @staticmethod
    def qibocal_backend(backend: BaseBackend) -> QibocalEmulatorBackend:
        """Return ``backend`` as the Qibocal backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, QibocalEmulatorBackend):
            raise TypeError(
                f"Qibocal tasks need a QibocalEmulatorBackend, got {type(backend).__name__}"
            )
        return backend

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        """Resolve the declared inputs from the qubit's stored calibration."""
        declarations = self.__class__.input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.qibocal_backend(backend).get_qubit_calibration_data(qid)
            resolved = resolve_database_inputs(declarations, stored, self.input_parameters)
            # Keep what was stored before failing: QDash applies input overrides after a failed
            # resolve_inputs, and they may supply only the missing inputs.
            self.input_parameters = resolved.inputs
            resolved.raise_for_missing()

    def platform_inputs(self) -> dict[str, float]:
        """Return the resolved inputs the platform takes, in QDash units."""
        values: dict[str, float] = {}
        for key, parameter in self.input_parameters.items():
            name = parameter.parameter_name or key
            if name in QIBOLAB_CONVERTERS and parameter.value is not None:
                values[name] = float(parameter.value)
        return values

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the run, then apply the final effective inputs to the platform.

        The request is built first, so invalid run parameters fail before the platform is
        changed.

        Raises:
            TypeError: If a run parameter has the wrong type.
            ValueError: If the run parameters do not make a valid protocol run.

        """
        self.build_request()
        self.qibocal_backend(backend).apply_qubit_parameters(qid, self.platform_inputs())

    @abstractmethod
    def build_request(self) -> ProtocolRequest:
        """Check the run parameters and return this task's protocol request.

        It only validates and builds: it never touches the platform, because ``prepare_run``
        calls it to fail an invalid run before the inputs are applied.

        Raises:
            TypeError: If a run parameter has the wrong type.
            ValueError: If the run parameters do not make a valid protocol run.

        """

    def protocol_request(self, parameters: Mapping[str, Any]) -> ProtocolRequest:
        """Return a request to run this task's :attr:`protocol` with ``parameters``."""
        return ProtocolRequest(protocol=self.protocol, parameters=parameters)

    def run_bounds(self, key: str) -> tuple[float, float, float]:
        """Return the ``(start, stop, step)`` bounds of sweep run parameter ``key``.

        Qibocal takes the bounds and builds the sweep itself, so the points are not expanded.

        Raises:
            ValueError: If the parameter has no bounds or its bounds are invalid.

        """
        bounds = self.optional_run_bounds(key)
        if bounds is None:
            raise ValueError(f"{self.name} run parameter {key!r} needs [start, stop, step]")
        return bounds

    def integer_run_bounds(self, key: str) -> tuple[int, int, int]:
        """Return the bounds of sweep run parameter ``key`` as integers.

        A bound with a fractional part is rejected instead of being truncated, which
        would otherwise turn a step such as ``0.5`` into ``0``.

        Raises:
            ValueError: If the parameter has no bounds, its bounds are invalid, or a bound
                is not a whole number.

        """
        bounds = self.run_bounds(key)
        if not all(float(bound).is_integer() for bound in bounds):
            raise ValueError(
                f"{self.name} run parameter {key!r} needs whole-number bounds: {bounds!r}"
            )
        start, stop, step = (int(bound) for bound in bounds)
        return start, stop, step

    def optional_run_bounds(self, key: str) -> tuple[float, float, float] | None:
        """Return the bounds of sweep run parameter ``key``, or ``None`` when it is blank.

        A snapshot recorded before ``key`` existed falls back to its declared default.
        See :func:`sweep_bounds` for the accepted bounds.

        Raises:
            ValueError: If the bounds are not a valid ``[start, stop, step]`` sweep.

        """
        parameter = self.run_parameters.get(key)
        if parameter is None:
            parameter = self.run_spec[key].create_model()
        return sweep_bounds(self.name, key, parameter.value, parameter.value_type)

    @override
    def validate_run_snapshot(self, parameters: Mapping[str, Any]) -> None:
        """Reject a snapshot whose recorded sweep bounds this task cannot replay.

        This runs on the raw snapshot, before QDash rebuilds the run parameter models,
        because that rebuild turns a recorded bool bound into an integer.

        Raises:
            ValueError: If a recorded sweep is not a valid ``[start, stop, step]`` sweep.

        """
        for key, declaration in self.run_spec.items():
            if key not in parameters or declaration.value_type not in BOUNDED_SWEEP_VALUE_TYPES:
                continue
            recorded = parameters[key]
            if isinstance(recorded, Mapping):
                value = recorded.get("value")
                value_type = recorded.get("value_type", declaration.value_type)
            else:
                value, value_type = recorded, declaration.value_type
            sweep_bounds(self.name, key, value, value_type)

    def run_protocol(self, backend: BaseBackend, qid: str, request: ProtocolRequest) -> RunResult:
        """Run the Qibocal protocol of ``request`` on ``qid``."""
        output = self.qibocal_backend(backend).run_protocol(
            request.protocol, [qid], dict(request.parameters)
        )
        return RunResult(raw_result=output)

    @override
    def extract_raw_data(self, backend: BaseBackend, qid: str, run_result: RunResult) -> list[Any]:
        """Return the acquired data of the task's qubit, saved before the fit runs.

        A single-qubit run records one target; any other output has no qubit to export.
        """
        output = self.protocol_output(run_result)
        if len(output.targets) != 1:
            return []
        target = output.targets[0]
        return [self.pre_fit_raw_data(output, target)]

    def pre_fit_raw_data(self, output: ProtocolOutput, target: QubitTarget) -> PreFitRawData:
        """Return the protocol's acquired data for ``target`` as raw data.

        Raises:
            NotImplementedError: The task does not export raw data.

        """
        raise NotImplementedError(f"{type(self).__name__} does not export raw data")

    def raw_data(
        self, target: QubitTarget, data: np.ndarray, axes: Mapping[str, Any]
    ) -> PreFitRawData:
        """Return pre-fit ``data`` and its sweep ``axes`` tagged with this task's protocol."""
        return PreFitRawData(
            target=str(target),
            data=np.asarray(data),
            axes={name: np.asarray(values, dtype=float) for name, values in axes.items()},
            source_type=f"qibocal.{self.protocol}",
        )

    @staticmethod
    def protocol_output(run_result: RunResult) -> ProtocolOutput:
        """Return the protocol output a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        output = run_result.raw_result
        if not isinstance(output, ProtocolOutput):
            raise TypeError(f"Expected a ProtocolOutput, got {type(output).__name__}")
        return output


def finite_or_none(value: Any) -> float | None:
    """Return ``value`` as a float when it is a finite number, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
