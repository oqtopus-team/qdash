"""Static shapes of the metric runtime's JSON messages and serialized results.

The executor, the data broker (:mod:`.broker`), the worker (:mod:`.worker`) and the metric
runner (``agent-runtime/metric-runner/protocol.ts``) exchange plain JSON. These ``TypedDict``
types name the shape each side builds; nothing validates them at run time, so a value read
from the wire is only as trustworthy as its sender. The API validates worker results again
with the Pydantic models of :mod:`qdash.datamodel.metric_script` before responding.

A key marked ``NotRequired`` is omitted from the JSON, not sent as ``null``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, NotRequired, Protocol, TypedDict, overload

if TYPE_CHECKING:
    from qdash.api.metric_runtime.sdk import MetricResultKind, MetricTarget
    from qdash.datamodel.metric_script import CellStatus

BrokerOp = Literal["metrics_config", "topology", "latest", "history"]
MetricKind = Literal["qubit", "coupling"]
"""Catalog section of a metric: ``qubit_metrics`` or ``coupling_metrics``."""


# -- data broker answers ------------------------------------------------------------


class MetricCatalogEntryDict(TypedDict):
    title: str
    unit: str
    scale: float
    description: str


class MetricsCatalogDict(TypedDict):
    """Answer to ``metrics_config``; also served by ``GET /metric-scripts/catalog``."""

    qubit_metrics: dict[str, MetricCatalogEntryDict]
    coupling_metrics: dict[str, MetricCatalogEntryDict]


class GridPositionDict(TypedDict):
    row: int
    col: int


class TopologyPayloadDict(TypedDict):
    """Answer to ``topology``; qubit and MUX IDs are JSON object keys, so strings."""

    qubits: dict[str, GridPositionDict]
    couplings: list[list[int]]
    muxes: dict[str, list[int]]


class LatestMetricEntryDict(TypedDict):
    """One target of a ``latest`` answer, which maps normalized target IDs to entries."""

    value: float
    task_id: str | None
    execution_id: str | None


LatestMetricDict = dict[str, LatestMetricEntryDict]


class HistoryRawDict(TypedDict):
    """Task result fields kept with a history record for scripts that need them."""

    name: str
    qid: str
    status: str
    error: object
    """The stored output's ``error`` entry, untyped Mongo data."""
    excluded_reason: str


class HistoryRecordDict(TypedDict):
    value: float | None
    unit: str | None
    timestamp: str
    task_id: str | None
    execution_id: str | None
    excluded: bool
    raw: HistoryRawDict


class HistoryResponseDict(TypedDict):
    """Answer to ``history``: ``start``/``end`` are the span actually read."""

    records: list[HistoryRecordDict]
    clamped: bool
    start: str
    end: str


BrokerData = MetricsCatalogDict | TopologyPayloadDict | LatestMetricDict | HistoryResponseDict


class BrokerOkAnswerDict(TypedDict):
    ok: Literal[True]
    data: BrokerData


class BrokerErrorAnswerDict(TypedDict):
    ok: Literal[False]
    error: str


BrokerAnswerDict = BrokerOkAnswerDict | BrokerErrorAnswerDict
"""The answer line to one worker ``CALL`` (the runner adds ``type: "answer"``)."""


class BrokerCall(Protocol):
    """``ctx._call(op, **args)``: each data request's arguments and answer.

    The broker function returns unvalidated JSON; this table is where the SDK trusts it.
    """

    @overload
    def __call__(self, op: Literal["metrics_config"]) -> MetricsCatalogDict: ...
    @overload
    def __call__(self, op: Literal["topology"]) -> TopologyPayloadDict: ...
    @overload
    def __call__(
        self, op: Literal["latest"], *, kind: MetricKind, metric: str
    ) -> LatestMetricDict: ...
    @overload
    def __call__(
        self,
        op: Literal["history"],
        *,
        kind: MetricKind,
        metric: str,
        target: str,
        start: str,
        end: str,
    ) -> HistoryResponseDict: ...


# -- diagnostics ----------------------------------------------------------------------


class DiagnosticDict(TypedDict):
    """Where a script failed; position keys are omitted when unknown."""

    message: str
    line: NotRequired[int]
    column: NotRequired[int]
    function: NotRequired[str]


# -- script metadata ------------------------------------------------------------------


class ParameterMetadataDict(TypedDict):
    default: float | int | str | bool
    label: str
    kind: str
    """``integer``, ``number``, ``boolean`` or ``choice``."""
    min: float | None
    max: float | None
    step: float | None
    unit: str
    choices: list[str] | None


class CatalogMetricDict(TypedDict):
    """Metadata of one ``@metric`` function, stored with a script revision."""

    id: str
    title: str
    unit: str
    target: MetricTarget
    result: MetricResultKind
    hops: list[int]
    parameters: dict[str, ParameterMetadataDict]
    has_legend: bool


class LegendItemDict(TypedDict):
    color: str
    label: str


class LegendStopDict(TypedDict):
    value: float
    color: str


class SerializedLegendDict(TypedDict):
    """A legend for display: ``items`` for categorical, ``stops`` for continuous."""

    kind: Literal["categorical", "continuous"]
    items: list[LegendItemDict]
    stops: list[LegendStopDict]


# -- evaluated cells ------------------------------------------------------------------


class AssessmentCheckDict(TypedDict):
    label: str
    value: float | str | None


class SerializedAssessmentDict(TypedDict):
    checks: list[AssessmentCheckDict]
    estimates: list[str]
    count: int | None


class ReferenceDict(TypedDict):
    """An input a cell read, normalized from ``ctx.references``."""

    metric: str
    target: str
    task_id: str | None
    execution_id: str | None
    timestamp: str | None
    value: float | None
    unit: str | None


class SerializedSeriesPointDict(TypedDict):
    timestamp: str
    start: str | None
    end: str | None
    value: float | None
    count: int | None
    status: str
    """One of :data:`~qdash.api.metric_runtime.sdk.SERIES_STATUSES`."""
    reason: str | None


class CellBaseDict(TypedDict):
    """Target of a cell: ``qid`` for a qubit, ``source``/``target``/``hops`` for a pair."""

    key: str
    qid: str | None
    source: str | None
    target: str | None
    hops: int | None


class ScalarCellDict(CellBaseDict):
    status: CellStatus
    value: float | None
    color: str | None
    label: str | None
    message: str | None
    diagnostic: DiagnosticDict | None
    assessment: SerializedAssessmentDict | None
    references: list[ReferenceDict]


class SeriesCellDict(ScalarCellDict):
    """A series metric's cell: ``value`` and ``color`` stay ``None``."""

    series: list[SerializedSeriesPointDict] | None
    references_truncated: bool


SerializedCellDict = ScalarCellDict | SeriesCellDict


# -- worker requests and results ------------------------------------------------------


class CatalogRequestDict(TypedDict):
    mode: Literal["catalog"]
    source: str


class EvaluateRequestDict(TypedDict):
    mode: Literal["evaluate"]
    source: str
    metric_id: str
    chip_id: str
    start: str
    end: str
    params: dict[str, Any]
    targets: NotRequired[list[str]]
    """Series metrics only; scalar metrics are evaluated for the whole chip."""


WorkerRequestDict = CatalogRequestDict | EvaluateRequestDict
"""The job without its limits: the executor adds ``memory_mb`` and ``timeout_seconds``
(and ``v`` in socket mode) when it sends the request line."""


class CatalogResultDict(TypedDict):
    metrics: list[CatalogMetricDict]


class EvaluationResultDict(TypedDict):
    metric: CatalogMetricDict
    params: dict[str, Any]
    legend: SerializedLegendDict | None
    cells: list[SerializedCellDict]
    notices: list[str]


WorkerResultDict = CatalogResultDict | EvaluationResultDict


class WorkerOkReplyDict(TypedDict):
    ok: Literal[True]
    result: WorkerResultDict
    skipped_limits: list[str]
    log: str
    log_truncated: bool


class WorkerErrorReplyDict(TypedDict):
    """A script-level failure, or a result that could not be encoded as JSON."""

    ok: Literal[False]
    error: str
    diagnostics: list[DiagnosticDict]
    log: str
    log_truncated: bool


WorkerReplyDict = WorkerOkReplyDict | WorkerErrorReplyDict
"""The worker's ``RESULT`` line."""
