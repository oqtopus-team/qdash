"""Per-target conditions that decide, from what this run measured, whether an op may run.

A :class:`ConditionGate` is one decision about one target: whether the ops it reads succeeded
(``status``), or also measured a metric that meets a threshold (``metric``). An op lists the
gates it needs in ``TaskRun.gate_ids``; the scheduler evaluates each gate once, as soon as
everything it reads ended, so a target goes on without waiting for the other targets. To
decide only once a whole set of ops ended, put a barrier before the gate
(:attr:`ConditionGate.after_op_id`): the gate itself stays the same.

Gates and decisions are plain frozen values. They name ops, never callbacks, and the values
compared are the ones the ops of this run reported (``OpOutcome.outputs``): a missing value is
missing, whatever the parameter store still holds from an earlier run.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from qdash.workflow.core.operation import measurement_problem

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.core.operation import TaskRun

__all__ = [
    "DELEGATED",
    "MISSING",
    "ConditionGate",
    "ConditionKind",
    "GateDecision",
    "GateState",
    "PlannedFilter",
    "delegated_result",
    "evaluate_gate",
    "normalize_metric_value",
]

ConditionKind = Literal["status", "metric"]
GateState = Literal["pending", "eligible", "excluded"]

MISSING = "missing"
"""Outcome of an op a gate reads that never was part of the run on its target."""
DELEGATED = "delegated"
"""Outcome of an op that ran on another target on this one's behalf (one resource the two
share needs measuring once): no failure of the step here, but no result of the op either."""


def delegated_result(op: TaskRun, status: str) -> bool:
    """Whether ``op``, which ended as ``status``, reads as :data:`DELEGATED`: another op
    measured it (``TaskRun.measured_by``), and the target goes on after it. One whose failure
    stops its target reads as that failure."""
    return op.measured_by is not None and (
        status == "succeeded" or (status in ("failed", "ambiguous") and op.on_failure == "continue")
    )


_UNFINISHED = frozenset({"pending", "ready", "running"})
_NO_RESULT = "no result for target"


def _check_condition(
    owner: str, kind: ConditionKind, metric: str | None, threshold: float | None
) -> None:
    if kind == "status" and (metric is not None or threshold is not None):
        raise ValueError(f"{owner}: a status condition takes no metric or threshold")
    if kind == "metric" and (
        metric is None or metric == "" or threshold is None or math.isnan(threshold)
    ):
        raise ValueError(f"{owner}: a metric condition needs a metric and a threshold")


@dataclass(frozen=True, slots=True)
class ConditionGate:
    """Whether ``target`` passes the filter ``filter_id`` (the step key of the filter).

    ``op_ids`` are exactly the ops it reads, in call order: one for a single call, every op
    of the step on ``target`` for a whole step, none when the step did not run on it. Every
    one must have succeeded. One that ran on another target for this one
    (:data:`DELEGATED`) counts as succeeded when the whole step is read, and as no result when
    that call alone is (``source_call_id``).

    For a ``metric`` gate, ``metric_op_id`` must also have measured at least ``threshold``: the
    value is the first of ``metric_outputs`` it reported, and no other op stands in for it.
    ``None`` is a metric nothing measured on the target.

    ``after_op_id`` is a barrier to wait for as well, however it ended. ``source_step`` is what
    was read, for records.
    """

    gate_id: str
    filter_id: str
    target: str
    kind: ConditionKind
    op_ids: tuple[str, ...]
    metric: str | None = None
    threshold: float | None = None
    metric_op_id: str | None = None
    metric_outputs: tuple[str, ...] = ()
    after_op_id: str | None = None
    source_step: str | None = None
    source_call_id: str | None = None

    def __post_init__(self) -> None:
        _check_condition(f"gate {self.gate_id!r}", self.kind, self.metric, self.threshold)
        if self.metric_op_id is not None and self.metric_op_id not in self.op_ids:
            raise ValueError(
                f"gate {self.gate_id!r}: the metric is read from {self.metric_op_id!r}, not one "
                f"of the ops {self.op_ids}"
            )

    @property
    def reads(self) -> tuple[str, ...]:
        """Every op that must end before the gate is decided, each once."""
        after = () if self.after_op_id is None else (self.after_op_id,)
        return tuple(dict.fromkeys((*self.op_ids, *after)))

    def to_json(self) -> dict[str, Any]:
        """Canonical JSON form, used for plan digests."""
        return {
            **asdict(self),
            "op_ids": list(self.op_ids),
            "metric_outputs": list(self.metric_outputs),
        }


@dataclass(frozen=True, slots=True)
class GateDecision:
    """What a gate decided for its target, and why it excluded it."""

    gate_id: str
    filter_id: str
    target: str
    state: GateState
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PlannedFilter:
    """A filter of a plan, for records: what it reads and the targets it decides on. It
    exists also when nothing follows it, or when it has no target to decide on."""

    filter_id: str
    kind: ConditionKind
    targets: tuple[str, ...]
    source_step: str
    source_call_id: str | None = None
    metric: str | None = None
    threshold: float | None = None

    def __post_init__(self) -> None:
        _check_condition(f"filter {self.filter_id!r}", self.kind, self.metric, self.threshold)


def _metric_scalar(parameter: Any) -> Any:
    """The value of a task output: a ``ParameterModel``-like object's or a serialized one's
    ``value``, else the output itself."""
    if isinstance(parameter, dict):
        return parameter.get("value")
    return parameter.value if hasattr(parameter, "value") else parameter


def normalize_metric_value(parameter: Any) -> float | None:
    """Normalize a task output parameter into a numeric workflow metric.

    Task outputs can cross a process boundary as serialized dictionaries, while in-process
    execution returns ``ParameterModel``-like objects. Raw numeric values are accepted too.
    """
    value = _metric_scalar(parameter)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Metric value must be numeric, got {value!r}") from exc


def evaluate_gate(
    gate: ConditionGate,
    op_outcomes: Mapping[str, str],
    op_outputs: Mapping[str, Mapping[str, Any]],
) -> GateDecision:
    """Decide ``gate`` from how the ops it reads ended and what they measured in this run.

    ``op_outcomes`` maps op IDs to their status (an absent op has not ended; :data:`MISSING`
    is one that never ran on the target, :data:`DELEGATED` one another target ran for it),
    ``op_outputs`` to their outputs by name.
    """

    def decided(state: GateState, reason: str = "") -> GateDecision:
        return GateDecision(gate.gate_id, gate.filter_id, gate.target, state, reason)

    if any(op_outcomes.get(op_id, "pending") in _UNFINISHED for op_id in gate.reads):
        return decided("pending")
    statuses = [(op_id, op_outcomes[op_id]) for op_id in gate.op_ids]
    no_result = {MISSING} if gate.source_call_id is None else {MISSING, DELEGATED}
    if all(status in no_result for _, status in statuses):
        return decided("excluded", _NO_RESULT)
    for op_id, status in statuses:
        if status not in ("succeeded", DELEGATED):
            return decided("excluded", f"{op_id} {status}")
    if gate.kind == "status":
        return decided("eligible")
    problem = _metric_problem(gate, op_outputs)
    return decided("eligible") if problem is None else decided("excluded", problem)


def _metric_problem(gate: ConditionGate, op_outputs: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Why the metric ``gate`` reads does not meet its threshold, or ``None``."""
    metric, threshold = gate.metric or "", gate.threshold
    outputs = op_outputs.get(gate.metric_op_id or "", {})
    values = (_metric_scalar(outputs.get(name)) for name in gate.metric_outputs)
    raw = next((value for value in values if value is not None), None)
    if raw is None:
        return f"missing metric {metric}"
    problem = measurement_problem(raw)
    if problem is not None:
        return f"metric {metric} is {problem}: {raw!r}"
    try:
        value = normalize_metric_value(raw)
    except ValueError:
        return f"metric {metric} is not numeric: {raw!r}"
    if value is None or threshold is None or value < threshold:
        return f"metric {metric} = {value} < threshold {threshold}"
    return None
