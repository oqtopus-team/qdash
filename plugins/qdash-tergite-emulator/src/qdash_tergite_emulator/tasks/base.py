"""Shared behavior of the calibration tasks that run on the ``tergite_emulator`` backend.

A task resolves its ``input_spec`` from the QDash calibration database in preprocess, supplies
the resolved values as the qubit's Tergite device state just before it runs, runs one Tergite
node, and turns the values the node stored into QDash outputs in QDash units. A concrete task
only declares its node, its parameters, and how its figure is drawn.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from typing import Any, ClassVar

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BaseTask,
    FigureArtifact,
    InputParameterModel,
    InputParameterSpec,
    PostProcessResult,
    PreFitRawData,
    PreProcessResult,
    RunResult,
    batch_run_stub,
    convert_unit,
    parse_unit,
    unit_family,
)
from qdash_tergite_emulator.backend import NodeExecutionOutput, TergiteEmulatorBackend
from qdash_tergite_emulator.units import (
    TERGITE_FIELDS,
    from_tergite_value,
    sweep_in_display_unit,
)

CALIBRATED = "calibrated"


def _stored_in_declared_unit(
    name: str, declaration: InputParameterSpec, stored: Mapping[str, Any]
) -> tuple[Any, Any]:
    """Return a stored value and error in the unit ``declaration`` declares.

    Values without a stored unit, or whose declared unit is not a frequency or time, are
    returned unchanged.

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
            f"{str(declaration.unit)!r}"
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
) -> tuple[dict[str, InputParameterModel], list[str]]:
    """Resolve ``declarations`` against one qubit's stored calibration data.

    A declaration reads its ``parameter_name`` (or its key), then its aliases, then its
    fallback names. A missing input keeps its current model. Every stored input is resolved
    even when another is missing, so a caller can keep them while an override supplies the
    rest.

    Returns:
        The resolved inputs, and the names of the ``database_required`` inputs not stored.

    Raises:
        ValueError: If a stored unit does not convert.

    """
    resolved = dict(current)
    missing: list[str] = []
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
                missing.append(lookup)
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
    return resolved, missing


def _json_number(value: Any) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


def _json_numbers(values: np.ndarray) -> list[float | None]:
    return [_json_number(value) for value in np.ravel(values)]


def s21_figure(
    output: NodeExecutionOutput,
    *,
    x: str,
    title: str,
    marker: float | None = None,
    marker_label: str = "",
) -> dict[str, Any]:
    """Return a Plotly figure, as JSON, of ``|S21|`` against sweep ``x``.

    Every other sweep becomes one trace per value, so a 2D node (amplitude by frequency,
    delay by detuning, repetition by delay) shows each of its rows. ``marker`` draws a
    vertical line at a value in the display unit of ``x``.
    """
    magnitude = np.abs(np.asarray(output.s21))
    axis = output.dims.index(x)
    rows = np.moveaxis(magnitude, axis, -1)
    others = [dim for dim in output.dims if dim != x]
    x_values, x_unit = sweep_in_display_unit(x, output.coords[x])
    other_values = [sweep_in_display_unit(dim, output.coords[dim]) for dim in others]
    traces: list[dict[str, Any]] = []
    for index in itertools.product(*(range(size) for size in rows.shape[:-1])):
        label = ", ".join(
            f"{dim}={values[i]:.4g}{' ' + unit if unit else ''}"
            for dim, (values, unit), i in zip(others, other_values, index, strict=True)
        )
        traces.append(
            {
                "type": "scatter",
                "mode": "lines+markers",
                "x": _json_numbers(x_values),
                "y": _json_numbers(rows[index]),
                "name": label or "|S21|",
            }
        )
    layout: dict[str, Any] = {
        "title": {"text": title},
        "xaxis": {"title": {"text": f"{x} ({x_unit})" if x_unit else x}},
        "yaxis": {"title": {"text": "|S21| (a.u.)"}},
        "showlegend": len(traces) > 1,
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
    return {"data": traces, "layout": layout}


class TergiteEmulatorTask(BaseTask):
    """Base class of the ``tergite_emulator`` backend's tasks; registers no task itself."""

    backend: str = "tergite_emulator"
    name: str = ""
    # Tergite node (a NodeEnum value) each concrete task runs.
    node: ClassVar[str] = ""
    # The sweep drawn on the figure's x axis, and the output marked on it, if any.
    plot_x: ClassVar[str] = ""
    plot_marker: ClassVar[str | None] = None

    @staticmethod
    def tergite_backend(backend: BaseBackend) -> TergiteEmulatorBackend:
        """Return ``backend`` as the Tergite backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.

        """
        if not isinstance(backend, TergiteEmulatorBackend):
            raise TypeError(
                f"Tergite tasks need a TergiteEmulatorBackend, got {type(backend).__name__}"
            )
        return backend

    @override
    def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
        """Resolve the declared inputs from the qubit's stored calibration."""
        declarations = self.__class__.input_spec
        if declarations and qid and not self.input_parameters_from_snapshot:
            stored = self.tergite_backend(backend).calibration_data(qid)
            resolved, missing = resolve_inputs(declarations, stored, self.input_parameters)
            # Keep what was stored before failing: QDash applies input overrides after a failed
            # preprocess, and they may supply only the missing inputs.
            self.input_parameters = resolved
            if missing:
                names = ", ".join(repr(name) for name in missing)
                raise ValueError(
                    f"Required input parameter {names} was not found in the calibration database"
                )
        return PreProcessResult(
            input_parameters=self.input_parameters, run_parameters=self.run_parameters
        )

    def tergite_inputs(self) -> dict[str, float]:
        """Return the resolved inputs that have a Tergite field, in QDash units."""
        return {
            key: parameter.value
            for key, parameter in self.input_parameters.items()
            if key in TERGITE_FIELDS and parameter.value is not None
        }

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check that the final effective inputs can be supplied to Tergite for ``qid``.

        Nothing is applied here: :meth:`run` supplies the inputs and runs the node under one
        lock, so another task on the same qubit cannot replace them in between.

        Raises:
            ValueError: If an input is not finite or ``qid`` has no Tergite qubit name.
            TypeError: If an input is a bool or not a number.

        """
        self.tergite_backend(backend).check_parameters(qid, self.tergite_inputs())

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        """Run this task's Tergite node on ``qid`` with the task's own inputs.

        The inputs replace whatever an earlier task supplied for the qubit, even when there
        are none.
        """
        output = self.tergite_backend(backend).run_node(
            self.node, qid, parameters=self.tergite_inputs()
        )
        return RunResult(raw_result=output)

    @staticmethod
    def node_output(run_result: RunResult) -> NodeExecutionOutput:
        """Return the node output a ``run`` stored.

        Raises:
            TypeError: If the run result holds something else.

        """
        output = run_result.raw_result
        if not isinstance(output, NodeExecutionOutput):
            raise TypeError(f"Expected a NodeExecutionOutput, got {type(output).__name__}")
        return output

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Return the node's complex S21 and its sweeps, saved before postprocessing."""
        output = self.node_output(run_result)
        return [
            PreFitRawData(
                target=output.target,
                data=np.asarray(output.s21),
                axes={name: np.asarray(values) for name, values in output.coords.items()},
                source_type=f"tergite_tuner.{output.node_name}",
            )
        ]

    def read_outputs(self, output: NodeExecutionOutput) -> dict[str, tuple[float, float | None]]:
        """Return each declared output's value and error in QDash units.

        Raises:
            ValueError: If the node did not calibrate the qubit, or an output is missing, not
                finite, or not positive.

        """
        if output.calibration_status != CALIBRATED:
            raise ValueError(
                f"Tergite node {output.node_name} reported "
                f"{output.calibration_status or 'no calibration status'} for {output.target}"
            )
        values: dict[str, tuple[float, float | None]] = {}
        for name in self.__class__.output_spec:
            path = TERGITE_FIELDS[name].path
            raw = output.transmon_result.get(path)
            if raw is None:
                raise ValueError(f"Tergite node {output.node_name} stored no {path}")
            try:
                value = from_tergite_value(name, raw)
            except (TypeError, ValueError) as e:
                raise ValueError(f"Tergite node {output.node_name} stored {path}={raw!r}") from e
            if value <= 0:
                raise ValueError(
                    f"Tergite node {output.node_name} stored a non-positive {path}={raw!r}"
                )
            values[name] = (value, self._error(name, output.transmon_result.get(f"{path}_error")))
        return values

    @staticmethod
    def _error(name: str, raw: Any) -> float | None:
        """Return a Tergite fit error in QDash units, or ``None`` when it is not usable."""
        if raw is None:
            return None
        try:
            error = from_tergite_value(name, raw)
        except (TypeError, ValueError):
            return None
        return error if error >= 0 else None

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        """Turn the node's stored values into outputs and draw its figure.

        A node that did not calibrate the qubit, or stored an unusable value, rejects the
        result with ``validation_error``; the figure is still saved for inspection.
        """
        output = self.node_output(run_result)
        try:
            values = self.read_outputs(output)
        except ValueError as e:
            values, error = {}, f"{self.name} failed for qid={qid}: {e}"
        else:
            error = None
        marker = None if self.plot_marker is None else values.get(self.plot_marker)
        figure = FigureArtifact(
            png_bytes=output.figure_png,
            plotly_json=s21_figure(
                output,
                x=self.plot_x,
                title=f"{self.name} {qid} ({output.target}, Tergite {output.node_name})",
                marker=None if marker is None else marker[0],
                marker_label=self.plot_marker or "",
            ),
        )
        if error is not None:
            return PostProcessResult(output_parameters={}, figures=[figure], validation_error=error)
        for name, (value, value_error) in values.items():
            self.output_parameters[name].value = value
            self.output_parameters[name].error = value_error
        return PostProcessResult(
            output_parameters=self.attach_execution_id(execution_id), figures=[figure]
        )

    @override
    @batch_run_stub
    def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
        """Tergite tasks run one qubit at a time."""
        raise NotImplementedError(f"{self.name} does not support batch execution")
