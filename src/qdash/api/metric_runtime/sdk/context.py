"""The ``ctx`` passed to metric functions: topology and broker-backed data access."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from qdash.api.metric_runtime.sdk.primitives import (
    MissingData,
    Quantity,
    QubitPair,
    coupling_id,
    qid,
    timestamp,
    unit_name,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

    from qdash.api.metric_runtime import types as rt
    from qdash.api.metric_runtime.sdk.primitives import BrokerFunction


class Topology:
    """Positions, couplings and MUXes of the evaluated chip.

    Attributes:
        raw: ``{"qubits": {qid: {"row", "col"}}, "couplings": [[a, b], ...], "muxes": {...}}``.
        positions: Normalized qubit ID → ``(row, col)``.
    """

    def __init__(self, raw: rt.TopologyPayloadDict) -> None:
        self.raw = raw
        self.positions: dict[str, tuple[int, int]] = {
            qid(key): (int(value["row"]), int(value["col"]))
            for key, value in raw.get("qubits", {}).items()
        }
        self._at = {position: key for key, position in self.positions.items()}
        if len(self._at) != len(self.positions):
            raise ValueError("Topology has duplicate qubit coordinates")
        adjacency: dict[str, set[str]] = {}
        for a, b in raw.get("couplings", []):
            first, second = qid(a), qid(b)
            adjacency.setdefault(first, set()).add(second)
            adjacency.setdefault(second, set()).add(first)
        self._neighbors = {key: sorted(values, key=int) for key, values in adjacency.items()}

    @property
    def qubits(self) -> list[str]:
        """Qubit IDs in numeric order."""
        return sorted(self.positions, key=int)

    def neighbors(self, target: str | int) -> list[str]:
        """Coupled qubits of ``target`` in numeric order (whole chip)."""
        return list(self._neighbors.get(qid(target), []))

    def pairs(self, hops: Iterable[int] = (1, 2)) -> list[QubitPair]:
        """Directed pairs in both directions at the requested distances (1 and/or 2)."""
        allowed = set(hops)
        positions = set(self.positions)
        adjacency = {
            key: set(self._neighbors.get(key, [])) & positions - {key} for key in self.qubits
        }
        result: list[QubitPair] = []
        for source in self.qubits:
            first = adjacency[source]
            second = set[str]().union(*(adjacency[mid] for mid in first)) - first - {source}
            for distance, targets in ((1, first), (2, second)):
                if distance in allowed:
                    result.extend(
                        QubitPair(source, target, distance) for target in sorted(targets, key=int)
                    )
        return result

    def offset(self, target: str | int, *, row: int = 0, col: int = 0) -> str | None:
        """ID of the qubit ``row``/``col`` steps away on the grid, or ``None``.

        Raises:
            KeyError: If ``target`` is not on the chip.
        """
        r, c = self.positions[qid(target)]
        return self._at.get((r + row, c + col))


@dataclass(frozen=True)
class Measurement:
    """One raw observation (one task result) from :meth:`MetricSeries.history`.

    Attributes:
        value: Pint Quantity.
        timestamp: Task start time in UTC.
        task_id: Task identifier, if known.
        execution_id: Execution identifier, if known.
        excluded: Whether the result was excluded from calibration statistics.
        raw: The record as sent by the broker.
    """

    value: Any
    timestamp: datetime
    task_id: str | None
    execution_id: str | None
    excluded: bool
    raw: rt.HistoryRecordDict = field(repr=False)


class AnalysisContext:
    """The ``ctx`` passed to metric functions.

    Attributes:
        chip_id: Evaluated chip.
        start: Period start (UTC).
        end: Period end (UTC).
        params: Effective parameter values (read-only mapping).
        data: ``data[metric_name][target]`` reads latest values and history.
        references: Input provenance recorded for the current cell.
    """

    def __init__(
        self,
        broker: BrokerFunction,
        chip_id: str,
        start: datetime,
        end: datetime,
        params: Mapping[str, Any] | None = None,
    ) -> None:
        if start > end:
            raise ValueError("Start must be before end")
        self._broker = broker
        self._call: rt.BrokerCall = self._request
        self.chip_id, self.start, self.end = chip_id, start, end
        self.params: MappingProxyType[str, Any] = MappingProxyType(dict(params or {}))
        self._catalog: rt.MetricsCatalogDict | None = None
        self._topology: Topology | None = None
        self._latest_values: dict[tuple[rt.MetricKind, str], rt.LatestMetricDict] = {}
        self._history: dict[str, list[rt.HistoryRecordDict]] = {}
        # Whatever ``record`` was given: scripts may add their own detail keys, and the
        # worker normalizes each entry when it serializes the cell.
        self.references: list[dict[str, Any]] = []
        self.data = MetricStore(self)
        self.notices: list[str] = []

    def _request(self, op: rt.BrokerOp, **args: str) -> Any:
        return self._broker(op, args)

    @property
    def catalog(self) -> rt.MetricsCatalogDict:
        """``{"qubit_metrics": {...}, "coupling_metrics": {...}}`` with title/unit/scale."""
        if self._catalog is None:
            self._catalog = self._call("metrics_config")
        return self._catalog

    @property
    def config(self) -> dict[str, rt.MetricCatalogEntryDict]:
        """Qubit metric catalog entries (playground compatibility)."""
        return self.catalog.get("qubit_metrics", {})

    @property
    def topology(self) -> Topology:
        """Topology of the evaluated chip."""
        if self._topology is None:
            self._topology = Topology(self._call("topology"))
        return self._topology

    def _latest(self, kind: rt.MetricKind, metric: str) -> rt.LatestMetricDict:
        key = (kind, metric)
        if key not in self._latest_values:
            self._latest_values[key] = self._call("latest", kind=kind, metric=metric)
        return self._latest_values[key]

    def metric_kind(self, metric: str) -> rt.MetricKind:
        """``"qubit"`` or ``"coupling"`` for a catalog metric.

        Raises:
            KeyError: If the metric is not in the QDash metrics catalog.
        """
        if metric in self.catalog.get("qubit_metrics", {}):
            return "qubit"
        if metric in self.catalog.get("coupling_metrics", {}):
            return "coupling"
        raise KeyError(
            f"Unknown metric '{metric}'; scripts read the QDash metrics catalog "
            "(qubit_metrics and coupling_metrics in config/domain/metrics.yaml, "
            "listed by GET /metric-scripts/catalog)"
        )

    def coupling_strength(self, source: str | int, target: str | int) -> Any:
        """Measured coupling strength as a Quantity, or ``None``.

        Both directions are tried; this is the one deliberate undirected lookup.
        """
        metric = "qubit_qubit_coupling_strength"
        config = self.catalog.get("coupling_metrics", {}).get(metric)
        if not config:
            return None
        records = self._latest("coupling", metric)
        s, t = qid(source), qid(target)
        for pair in (f"{s}-{t}", f"{t}-{s}"):
            raw = records.get(pair)
            value = raw.get("value") if raw else None
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                continue
            quantity = Quantity(value * config.get("scale", 1), unit_name(config["unit"]))
            self.record(
                metric,
                pair,
                task_id=raw.get("task_id") if raw else None,
                execution_id=raw.get("execution_id") if raw else None,
                timestamp=None,
                value=float(quantity.magnitude),
                unit=str(quantity.units),
            )
            return quantity
        return None

    def record(self, metric: str, target: str, **details: Any) -> None:
        """Add an input reference for the current cell; identical references are kept once."""
        reference = {"metric": metric, "target": target, **details}
        if reference not in self.references:
            self.references.append(reference)


class MetricStore:
    """``ctx.data``: select a catalog metric by name."""

    def __init__(self, ctx: AnalysisContext) -> None:
        self.ctx = ctx

    def __getitem__(self, metric: str) -> MetricTargets:
        """Return the target selector of ``metric``; unknown names raise ``KeyError``."""
        return MetricTargets(self.ctx, metric, self.ctx.metric_kind(metric))

    def __contains__(self, metric: object) -> bool:
        try:
            self.ctx.metric_kind(str(metric))
        except KeyError:
            return False
        return True


class MetricTargets:
    """``ctx.data[metric_name]``: select a qubit or a directed coupling."""

    def __init__(self, ctx: AnalysisContext, metric: str, kind: rt.MetricKind) -> None:
        self.ctx, self.metric, self.kind = ctx, metric, kind

    def __getitem__(self, target: str | int | QubitPair) -> MetricSeries:
        """Normalize ``target`` and return its series.

        Qubit metrics take a qubit ID (``0``, ``"0"`` and ``"Q00"`` are the same target).
        Coupling metrics take ``"0-1"`` or a :class:`QubitPair`; the direction matters.
        """
        if self.kind == "qubit":
            if isinstance(target, QubitPair):
                raise TypeError(
                    f"{self.metric} is a qubit metric; index it with a qubit ID, "
                    "for example pair.source"
                )
            return MetricSeries(self.ctx, self.metric, self.kind, qid(target))
        if isinstance(target, int):
            raise TypeError(f"{self.metric} is a coupling metric; index it with 'a-b' or a pair")
        return MetricSeries(self.ctx, self.metric, self.kind, coupling_id(target))


class MetricSeries:
    """``ctx.data[metric_name][target]``: latest value and history of one target.

    Units and the catalog scale are applied here; do not apply the scale again.
    """

    def __init__(self, ctx: AnalysisContext, metric: str, kind: rt.MetricKind, target: str) -> None:
        self.ctx, self.metric, self.kind, self.target = ctx, metric, kind, target

    @property
    def _label(self) -> str:
        return f"Q{self.target}" if self.kind == "qubit" else self.target

    def _config(self) -> rt.MetricCatalogEntryDict:
        section = "qubit_metrics" if self.kind == "qubit" else "coupling_metrics"
        return self.ctx.catalog[section][self.metric]

    def _finite(self, value: Any) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (float, int))
            or not math.isfinite(value)
        ):
            raise MissingData(f"No finite {self.metric} for {self._label}")
        return float(value)

    def _catalog_quantity(self, value: float) -> Any:
        config = self._config()
        return Quantity(value * config.get("scale", 1), unit_name(config["unit"]))

    def _record_quantity(self, value: float, native_unit: Any) -> Any:
        """Use the record's own unit when it is a physical unit compatible with the catalog.

        Records with no unit, ``a.u.`` or an incompatible unit hold raw catalog values
        (for example fidelities stored as 0.99 ``a.u.``), so the catalog scale applies.
        """
        catalog = self._catalog_quantity(value)
        if not isinstance(native_unit, str) or not native_unit.strip():
            return catalog
        try:
            native = Quantity(value, unit_name(native_unit))
        except Exception:
            return catalog
        if native.dimensionless or "[arbitrary]" in str(native.dimensionality):
            return catalog
        if native.dimensionality != catalog.dimensionality:
            return catalog
        return native

    def latest(self) -> Any:
        """Latest accepted value within the period as a Quantity.

        Completed, not excluded results only; the catalog unit and scale are applied.
        There is no fallback to values outside the period.

        Raises:
            MissingData: If the period holds no value for this target.
        """
        raw = self.ctx._latest(self.kind, self.metric).get(self.target)
        if not raw:
            raise MissingData(f"No {self.metric} for {self._label} in this period")
        quantity = self._catalog_quantity(self._finite(raw.get("value")))
        self.ctx.record(
            self.metric,
            self.target,
            task_id=raw.get("task_id"),
            execution_id=raw.get("execution_id"),
            timestamp=None,
            value=float(quantity.magnitude),
            unit=str(quantity.units),
        )
        return quantity

    def history(
        self,
        start: str | datetime | None = None,
        end: str | datetime | None = None,
        include_excluded: bool = False,
    ) -> list[Measurement]:
        """Raw observations within ``[start, end]`` (inclusive), oldest first.

        Args:
            start: Lower bound; defaults to ``ctx.start``. Needs a timezone.
            end: Upper bound; defaults to ``ctx.end``. Needs a timezone.
            include_excluded: Also return results excluded from statistics.

        Returns:
            One :class:`Measurement` per task result. Non-finite values are skipped.

        Raises:
            ValueError: If a bound has no timezone or ``start`` is after ``end``.
            BrokerError: If the request exceeds a broker cap.
        """
        lower = timestamp(start) if start is not None else self.ctx.start
        upper = timestamp(end) if end is not None else self.ctx.end
        if lower > upper:
            raise ValueError("Start must be before end")
        key = f"history:{self.kind}:{self.metric}:{self.target}:{lower.isoformat()}:{upper.isoformat()}"
        if key not in self.ctx._history:
            answer = self.ctx._call(
                "history",
                kind=self.kind,
                metric=self.metric,
                target=self.target,
                start=lower.isoformat(),
                end=upper.isoformat(),
            )
            if answer.get("clamped"):
                notice = (
                    f"history({self.metric}) span was clamped to {answer.get('start')} .. "
                    f"{answer.get('end')}"
                )
                if notice not in self.ctx.notices:
                    self.ctx.notices.append(notice)
            self.ctx._history[key] = answer.get("records", [])
        records: list[Measurement] = []
        for raw in self.ctx._history[key]:
            excluded = bool(raw.get("excluded", False))
            if excluded and not include_excluded:
                continue
            try:
                quantity = self._record_quantity(self._finite(raw.get("value")), raw.get("unit"))
            except MissingData:
                continue
            observed = timestamp(raw["timestamp"])
            record = Measurement(
                quantity,
                observed,
                raw.get("task_id"),
                raw.get("execution_id"),
                excluded,
                raw,
            )
            records.append(record)
            self.ctx.record(
                self.metric,
                self.target,
                task_id=record.task_id,
                execution_id=record.execution_id,
                timestamp=observed.isoformat(),
                value=float(quantity.magnitude),
                unit=str(quantity.units),
            )
        return sorted(records, key=lambda record: record.timestamp)
