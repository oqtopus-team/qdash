"""The ``@metric`` decorator, registered metric definitions, and script loading."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.api.metric_runtime.sdk.context import AnalysisContext
from qdash.api.metric_runtime.sdk.primitives import (
    ALLOWED_HOPS,
    SCRIPT_FILENAME,
    MetricResultKind,
    MetricTarget,
    Parameter,
    unit_name,
    units,
)
from qdash.api.metric_runtime.sdk.results import Legend

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import FunctionType

    from qdash.api.metric_runtime import types as rt

LegendSpec = Legend | Callable[[AnalysisContext], Legend] | None


@dataclass
class Metric:
    """A function registered with :func:`metric`."""

    id: str
    title: str
    unit: str
    function: Callable[..., Any]
    target: MetricTarget = "qubit"
    hops: tuple[int, ...] = (1, 2)
    parameters: dict[str, Parameter] = field(default_factory=dict)
    legend: LegendSpec = None
    result: MetricResultKind = "scalar"

    def metadata(self) -> rt.CatalogMetricDict:
        """Catalog entry stored with a script revision."""
        return {
            "id": self.id,
            "title": self.title,
            "unit": self.unit,
            "target": self.target,
            "result": self.result,
            "hops": list(self.hops),
            "parameters": {key: value.metadata() for key, value in self.parameters.items()},
            "has_legend": self.legend is not None,
        }


def metric(
    *,
    title: str,
    unit: str,
    target: str = "qubit",
    hops: Iterable[int] = (1, 2),
    parameters: dict[str, Parameter] | None = None,
    legend: LegendSpec = None,
    result: str = "scalar",
) -> Callable[[FunctionType], FunctionType]:
    """Expose a function ``(target, ctx)`` as a metric.

    ``target`` is a normalized qubit ID, or a :class:`QubitPair` for pair metrics. A scalar
    metric returns a number in ``unit``, a Quantity, ``None`` (not evaluated) or a
    :class:`CellResult`. A series metric returns a :class:`SeriesResult` or ``None``.

    Args:
        title: Display name; must not be empty.
        unit: Declared output unit; use ``dimensionless`` for ratios.
        target: ``qubit`` or ``pair``. Pair metrics run for both directions of every pair
            whose distance is in ``hops``, over the whole chip.
        hops: Pair distances the metric is meaningful for, a non-empty subset of ``(1, 2)``.
        parameters: Name → :class:`Parameter`; read effective values from ``ctx.params``.
        legend: A :class:`Legend`, or a function ``legend(ctx) -> Legend``. Scalar metrics only.
        result: ``scalar`` (default): one value per target, for maps and tables. ``series``:
            a time series per target, evaluated only for the qubits or directed pairs a
            panel selects (at most :data:`MAX_SERIES_TARGETS`) and drawn as a chart.

    Raises:
        ValueError: If ``target``, ``hops`` or ``result`` is invalid, or a series metric
            declares a legend.
        pint.errors.UndefinedUnitError: If ``unit`` is unknown.
    """
    if target not in ("qubit", "pair"):
        raise ValueError("target must be 'qubit' or 'pair'")
    hop_values = tuple(sorted(set(hops)))
    if not hop_values or not set(hop_values) <= ALLOWED_HOPS:
        raise ValueError("hops must be a non-empty subset of (1, 2)")
    if result not in ("scalar", "series"):
        raise ValueError("result must be 'scalar' or 'series'")
    if result == "series" and legend is not None:
        raise ValueError("Series metrics have no legend; series colors identify targets")
    units.Unit(unit_name(unit))
    declared_target: MetricTarget = "qubit" if target == "qubit" else "pair"
    declared_result: MetricResultKind = "series" if result == "series" else "scalar"

    def decorate(function: FunctionType) -> FunctionType:
        vars(function)["__qdash_metric__"] = Metric(
            function.__name__,
            title,
            unit,
            function,
            declared_target,
            hop_values,
            dict(parameters or {}),
            legend,
            declared_result,
        )
        return function

    return decorate


def load_source(source: str, filename: str = SCRIPT_FILENAME) -> dict[str, Metric]:
    """Compile a script under the import/builtin policy and collect its metrics.

    Raises:
        SyntaxError: If the script does not compile.
        ScriptPolicyError: If it imports a module outside the allowlist.
        ValueError: If no metric is defined or a declaration is invalid.
    """
    from qdash.api.metric_runtime.policy import script_builtins, validate_imports

    validate_imports(source, filename)
    namespace: dict[str, Any] = {
        "__name__": "qdash_user_metrics",
        "__file__": filename,
        "__builtins__": script_builtins(),
    }
    exec(compile(source, filename, "exec"), namespace)  # noqa: S102 - the purpose of the runtime
    definitions: dict[str, Metric] = {}
    for value in list(namespace.values()):
        definition = getattr(value, "__qdash_metric__", None)
        if not isinstance(definition, Metric):
            continue
        if definition.id in definitions and definitions[definition.id] is not definition:
            raise ValueError(f"Duplicate metric function: {definition.id}")
        if not isinstance(definition.title, str) or not definition.title.strip():
            raise ValueError("Metric titles must not be empty")
        if isinstance(definition.legend, Legend):
            definition.legend.serialize(definition.unit, definition.unit)
        elif definition.legend is not None and not callable(definition.legend):
            raise ValueError("legend must be a Legend or a function returning one")
        for key, parameter in definition.parameters.items():
            if not isinstance(key, str) or not key or not isinstance(parameter, Parameter):
                raise ValueError("Metric parameters must map names to Parameter values")
            parameter.validate(parameter.default)
        definitions[definition.id] = definition
    if not definitions:
        raise ValueError("No metrics found. Add a function decorated with @metric.")
    return definitions
