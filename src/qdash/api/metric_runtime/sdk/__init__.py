"""The ``qdash_metrics`` public API for metric scripts.

Scripts import from ``qdash_metrics`` only; the worker registers a module of that name whose
attributes are the names in :data:`PUBLIC_NAMES`. The API follows qdash-playground
(https://github.com/msk-ono/qdash-playground, Apache License 2.0), with these intentional
differences:

- The module is named ``qdash_metrics``.
- ``@metric`` accepts ``hops``: the pair distances a pair metric is evaluated for.
- ``CellResult.assessment`` may carry ``count`` (the sample count behind the value).
- ``@metric(result="series")`` declares a time series metric: it returns a
  :class:`SeriesResult` of :class:`SeriesPoint` values for each selected target instead of one
  value, and :func:`time_bins` builds UTC day or week bins over the period.
- Coupling metrics are read through ``ctx.data[name][pair]`` with a directed coupling ID
  (``"0-1"`` or a :class:`QubitPair`); there is no reverse-direction fallback.
  ``ctx.coupling_strength`` is the one deliberate undirected lookup.
- There is no ``ctx.api``: scripts have no network or API access. All data comes from the
  data broker in the API process.
- ``history()`` reads the explicit period ``[ctx.start, ctx.end]`` on the server instead of
  approximating it with ``within_days``. Explicit ``start``/``end`` arguments are still capped
  by the broker.

The data accessors call a *broker function* ``broker(op, args) -> data`` that the worker
connects to the parent process. Unit tests can pass any callable with that signature.
"""

from qdash.api.metric_runtime.sdk.context import (
    AnalysisContext,
    Measurement,
    MetricSeries,
    MetricStore,
    MetricTargets,
    Topology,
)
from qdash.api.metric_runtime.sdk.decorator import LegendSpec, Metric, load_source, metric
from qdash.api.metric_runtime.sdk.primitives import (
    ALLOWED_HOPS,
    MAX_SERIES_PERIOD_DAYS,
    MAX_SERIES_POINTS,
    MAX_SERIES_RESULT_BYTES,
    MAX_SERIES_TARGETS,
    MAX_TOTAL_SERIES_POINTS,
    SCRIPT_FILENAME,
    SERIES_STATUSES,
    TIME_BIN_UNITS,
    BrokerError,
    BrokerFunction,
    MetricResultKind,
    MetricTarget,
    MissingData,
    Parameter,
    ParameterValue,
    Quantity,
    QubitPair,
    color,
    coupling_id,
    qid,
    resolve_parameters,
    timestamp,
    unit_name,
    units,
)
from qdash.api.metric_runtime.sdk.results import (
    CellResult,
    Legend,
    SeriesPoint,
    SeriesResult,
    TimeBin,
    time_bins,
)

PUBLIC_NAMES = (
    "CellResult",
    "Legend",
    "Measurement",
    "MissingData",
    "Parameter",
    "Quantity",
    "QubitPair",
    "SeriesPoint",
    "SeriesResult",
    "TimeBin",
    "metric",
    "time_bins",
    "unit_name",
    "units",
)
"""Names exported by the ``qdash_metrics`` module."""

__all__ = [
    "ALLOWED_HOPS",
    "MAX_SERIES_PERIOD_DAYS",
    "MAX_SERIES_POINTS",
    "MAX_SERIES_RESULT_BYTES",
    "MAX_SERIES_TARGETS",
    "MAX_TOTAL_SERIES_POINTS",
    "PUBLIC_NAMES",
    "SCRIPT_FILENAME",
    "SERIES_STATUSES",
    "TIME_BIN_UNITS",
    "AnalysisContext",
    "BrokerError",
    "BrokerFunction",
    "CellResult",
    "Legend",
    "LegendSpec",
    "Measurement",
    "Metric",
    "MetricResultKind",
    "MetricSeries",
    "MetricStore",
    "MetricTarget",
    "MetricTargets",
    "MissingData",
    "Parameter",
    "ParameterValue",
    "Quantity",
    "QubitPair",
    "SeriesPoint",
    "SeriesResult",
    "TimeBin",
    "Topology",
    "color",
    "coupling_id",
    "load_source",
    "metric",
    "qid",
    "resolve_parameters",
    "time_bins",
    "timestamp",
    "unit_name",
    "units",
]
