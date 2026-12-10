"""Shared behavior of the calibration tasks that run on the ``qibocal_emulator`` backend.

A task resolves its ``input_spec`` from the QDash calibration database in preprocess,
applies the resolved values to the Qibolab platform just before it runs, runs one
Qibocal protocol, and turns the protocol's fit into QDash outputs in QDash units.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

import numpy as np
import plotly.graph_objects as go
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    InputParameterModel,
    InputParameterSpec,
    PreProcessResult,
    RunResult,
    batch_run_stub,
    convert_unit,
    parse_unit,
    unit_family,
)
from qdash_qibocal_emulator.backend import ProtocolOutput, QibocalEmulatorBackend, QubitTarget
from qdash_qibocal_emulator.units import QIBOLAB_CONVERTERS, ghz_range_to_hz, mhz_to_hz


def _stored_in_declared_unit(
    name: str, declaration: InputParameterSpec, stored: Mapping[str, Any]
) -> tuple[Any, Any]:
    """Return a stored value and error in the unit ``declaration`` declares.

    Values without a stored unit, or whose declared unit is not a frequency or time,
    are returned unchanged.

    Raises:
        ValueError: If the stored unit cannot convert to the declared unit.

    """
    value, error = stored.get("value"), stored.get("error")
    stored_unit = stored.get("unit")
    family = unit_family(declaration.unit)
    if family is None or not isinstance(stored_unit, str) or not stored_unit.strip():
        return value, error
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value, error
    try:
        source = parse_unit(stored_unit)
    except ValueError as e:
        raise ValueError(f"Input {name!r} is stored in unknown unit {stored_unit!r}") from e
    if source == declaration.unit:
        return value, error
    if unit_family(source) != family:
        raise ValueError(
            f"Input {name!r} is stored in {stored_unit!r}, which does not convert to "
            f"{declaration.unit.value!r}"
        )
    converted_error = (
        convert_unit(float(error), source, declaration.unit)
        if isinstance(error, (int, float)) and not isinstance(error, bool)
        else error
    )
    return convert_unit(float(value), source, declaration.unit), converted_error


def resolve_inputs(
    declarations: Mapping[str, InputParameterSpec],
    stored: Mapping[str, Any],
    current: Mapping[str, InputParameterModel],
) -> dict[str, InputParameterModel]:
    """Resolve ``declarations`` against one qubit's stored calibration data.

    A declaration reads its ``parameter_name`` (or its key), then its aliases, then its
    fallback names. A missing ``database_required`` input raises; any other missing
    input keeps its current model.

    Raises:
        ValueError: If a required input is not stored or a stored unit does not convert.

    """
    resolved = dict(current)
    for key, declaration in declarations.items():
        if declaration.resolution == "default_only":
            continue
        lookup = declaration.parameter_name or key
        names = (lookup, *declaration.parameter_aliases, *declaration.fallback_parameter_names)
        found = next(
            ((name, stored[name]) for name in names if isinstance(stored.get(name), Mapping)),
            None,
        )
        if found is None or found[1].get("value") is None:
            if declaration.resolution == "database_required":
                raise ValueError(
                    f"Required input parameter {lookup!r} was not found in the calibration database"
                )
            continue
        name, record = found
        value, error = _stored_in_declared_unit(name, declaration, record)
        baseline = resolved.get(key) or declaration.create_model()
        resolved[key] = InputParameterModel(
            parameter_name=name,
            qid_role=declaration.qid_role,
            value=value,
            value_type=declaration.value_type,
            error=error,
            unit=declaration.unit,
            description=record.get("description") or declaration.description,
            ui_group=declaration.ui_group,
            ui_group_collapsed=declaration.ui_group_collapsed,
            calibrated_at=record.get("calibrated_at") or baseline.calibrated_at,
            execution_id=record.get("execution_id", ""),
            task_id=record.get("task_id", ""),
        )
    return resolved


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


def frequency_sweep(frequency_range: Any, width_mhz: float, step_mhz: float) -> tuple[Any, ...]:
    """Return a Qibocal ``frequency`` range in Hz from QDash run parameters.

    An explicit ``(start, stop, step)`` range in GHz sweeps those absolute frequencies;
    without one, the sweep is centered on the platform's current frequency.
    """
    if frequency_range is not None:
        start, stop, step = (float(v) for v in frequency_range)
        return ghz_range_to_hz((start, stop, step))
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


class QibocalEmulatorTask(BaseTask):
    """Base class of the ``qibocal_emulator`` backend's tasks; registers no task itself."""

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
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Resolve the declared inputs from the qubit's stored calibration."""
        declarations = self.__class__.input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.qibocal_backend(backend).calibration_data(qid)
            self.input_parameters = resolve_inputs(declarations, stored, self.input_parameters)
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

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
        """Apply the final effective inputs to the platform before the protocol runs."""
        self.qibocal_backend(backend).apply_qubit_parameters(qid, self.platform_inputs())

    def input_value(self, key: str) -> float:
        """Return a resolved numeric input.

        Raises:
            ValueError: If the input has no finite numeric value.

        """
        value = self.input_parameters[key].value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"{self.name} input {key!r} has no numeric value: {value!r}")
        return float(value)

    def run_value(self, key: str) -> Any:
        """Return the raw value of run parameter ``key``."""
        return self.run_parameters[key].value

    def run_protocol(
        self, backend: BaseBackend, qid: str, parameters: Mapping[str, Any]
    ) -> RunResult:
        """Run this task's Qibocal protocol on ``qid``."""
        output = self.qibocal_backend(backend).run_protocol(self.protocol, [qid], parameters)
        return RunResult(raw_result=output)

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

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        """Qibocal tasks run one qubit at a time."""
        raise NotImplementedError(f"{self.name} does not support batch execution")


def finite_or_none(value: Any) -> float | None:
    """Return ``value`` as a float when it is a finite number, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
