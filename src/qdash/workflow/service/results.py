"""Typed result classes for calibration steps.

This module defines typed result objects that provide a clear interface
between calibration steps. Each step produces a specific result type,
making dependencies explicit and enabling type checking.

Result classes are intentionally backend-agnostic. The Step implementations
are responsible for constructing these objects from backend-specific data.

Example:
    from qdash.workflow.service.results import OneQubitResult, QubitCalibData

    result = OneQubitResult()
    result.add_qubit("Q00", QubitCalibData(
        status="success",
        x90_fidelity=0.95,
        t1=50.0,
    ))

    # Type-safe access
    fidelity = result.get_fidelity("Q00")  # float | None
    successful = result.successful_qids()  # list[str]
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from qdash.datamodel.calibration_spec import step_calls
from qdash.datamodel.task_call import TaskCallResult
from qdash.workflow.execution.call_results import (
    STOPPED_AFTER_FAILURE,
    failed_entry,
    skipped_entry,
    success_entry,
    summarize_target,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from qdash.datamodel.calibration_spec import CalibrationSpecStep

    # types.py imports this module at runtime for its result annotations.
    from qdash.workflow.execution.call_types import (
        CallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )
    from qdash.workflow.execution.session import SessionOpResult
    from qdash.workflow.service.types import StepResultsDict

    MetricExtractor = Callable[[dict[str, Any]], dict[str, float]]

# =============================================================================
# Base Result Types
# =============================================================================


def normalize_metric_value(parameter: Any) -> float | None:
    """Normalize a task output parameter into a numeric workflow metric.

    Task outputs can cross a Prefect process boundary as serialized dictionaries,
    while in-process execution returns ``ParameterModel``-like objects. Raw numeric
    values are also accepted for backwards compatibility.
    """
    if parameter is None:
        return None
    if isinstance(parameter, dict):
        parameter = parameter.get("value")
    elif hasattr(parameter, "value"):
        parameter = parameter.value
    if parameter is None:
        return None
    try:
        return float(parameter)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Metric value must be numeric, got {parameter!r}") from exc


class _CallAccess:
    """Ordered call results of one target, read from its raw step result."""

    raw: dict[str, Any]

    @property
    def calls(self) -> list[TaskCallResult]:
        """Every call of the step on this target, in call order."""
        entries = self.raw.get("calls")
        if not isinstance(entries, list):
            return []
        return [
            TaskCallResult.model_validate(entry) for entry in entries if isinstance(entry, dict)
        ]

    def call(self, call_id: str) -> TaskCallResult | None:
        """The result of one call by its call_id, or None if the step has no such call."""
        return next((call for call in self.calls if call.call_id == call_id), None)

    def calls_of(self, task_name: str) -> list[TaskCallResult]:
        """Every call of one task, in call order."""
        return [call for call in self.calls if call.name == task_name]

    def latest_call(self, task_name: str) -> TaskCallResult | None:
        """The last call of a task in the step, whatever its status."""
        calls = self.calls_of(task_name)
        return calls[-1] if calls else None

    def call_metric(self, call_id: str, name: str) -> float | None:
        """An output parameter of one call, or None when the call did not succeed.

        A failed or skipped call yields None even if an earlier call of the same
        task produced the parameter.
        """
        call = self.call(call_id)
        if call is None or call.status != "success":
            return None
        return normalize_metric_value(call.output.get(name))


@dataclass
class _TargetCalibData(_CallAccess):
    """Status, step-level metrics and raw result of one calibrated target."""

    status: Literal["success", "failed"] = "failed"
    metrics: dict[str, float] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def get_metric(self, name: str) -> float | None:
        """Get a metric by name."""
        return self.metrics.get(name)


@dataclass
class QubitCalibData(_TargetCalibData):
    """Calibration data for a single qubit.

    Attributes:
        status: Calibration status ("success" or "failed")
        metrics: Named metrics extracted from calibration (e.g., {"x90_fidelity": 0.95})
        raw: Raw backend-specific results, including the ordered ``calls``
    """


@dataclass
class CouplingCalibData(_TargetCalibData):
    """Calibration data for a coupling pair.

    Attributes:
        status: Calibration status ("success" or "failed")
        metrics: Named metrics extracted from calibration (e.g., {"zx90_fidelity": 0.92})
        raw: Raw backend-specific results, including the ordered ``calls``
    """


_CalibDataT = TypeVar("_CalibDataT", bound=_TargetCalibData)


# =============================================================================
# Step Result Classes
# =============================================================================


@dataclass
class OneQubitResult:
    """Result from a 1-qubit calibration step.

    Provides typed access to qubit calibration data with helper methods
    for filtering and querying results.

    Attributes:
        qubits: Mapping from qubit ID to calibration data
        step_id: The step that produced the result, when known
    """

    qubits: dict[str, QubitCalibData] = field(default_factory=dict)
    step_id: str = ""

    def add_qubit(self, qid: str, data: QubitCalibData) -> None:
        """Add calibration data for a qubit."""
        self.qubits[qid] = data

    def get_qubit(self, qid: str) -> QubitCalibData | None:
        """Get calibration data for a qubit."""
        return self.qubits.get(qid)

    def get_metric(self, qid: str, metric_name: str) -> float | None:
        """Get a specific metric for a qubit."""
        data = self.qubits.get(qid)
        return data.get_metric(metric_name) if data else None

    def get_status(self, qid: str) -> Literal["success", "failed"] | None:
        """Get calibration status for a qubit."""
        data = self.qubits.get(qid)
        return data.status if data else None

    def successful_qids(self) -> list[str]:
        """Get list of qubit IDs with successful calibration."""
        return sorted(qid for qid, data in self.qubits.items() if data.status == "success")

    def failed_qids(self) -> list[str]:
        """Get list of qubit IDs with failed calibration."""
        return sorted(qid for qid, data in self.qubits.items() if data.status == "failed")

    def filter_by_metric(self, metric_name: str, threshold: float) -> list[str]:
        """Get qubit IDs where metric meets threshold.

        Args:
            metric_name: Name of the metric to filter by
            threshold: Minimum value for the metric

        Returns:
            List of qubit IDs with metric >= threshold
        """
        return sorted(
            qid
            for qid, data in self.qubits.items()
            if (value := data.get_metric(metric_name)) is not None and value >= threshold
        )

    def all_qids(self) -> list[str]:
        """Get all qubit IDs."""
        return sorted(self.qubits.keys())

    def call_succeeded_qids(self, call_id: str) -> list[str]:
        """Qubit IDs on which one call succeeded."""
        return sorted(
            qid
            for qid, data in self.qubits.items()
            if (call := data.call(call_id)) is not None and call.status == "success"
        )

    def filter_by_call_metric(self, call_id: str, metric_name: str, threshold: float) -> list[str]:
        """Qubit IDs where one call's output parameter meets the threshold.

        Qubits whose call failed, was skipped, or lacks the parameter are left out;
        there is no fallback to another call of the same task.
        """
        return sorted(
            qid
            for qid, data in self.qubits.items()
            if (value := data.call_metric(call_id, metric_name)) is not None and value >= threshold
        )


@dataclass
class TwoQubitResult:
    """Result from a 2-qubit calibration step.

    Attributes:
        couplings: Mapping from coupling ID (e.g., "Q00-Q01") to calibration data
        step_id: The step that produced the result, when known
    """

    couplings: dict[str, CouplingCalibData] = field(default_factory=dict)
    step_id: str = ""

    def add_coupling(self, coupling_id: str, data: CouplingCalibData) -> None:
        """Add calibration data for a coupling."""
        self.couplings[coupling_id] = data

    def get_coupling(self, coupling_id: str) -> CouplingCalibData | None:
        """Get calibration data for a coupling."""
        return self.couplings.get(coupling_id)

    def successful_couplings(self) -> list[str]:
        """Get list of coupling IDs with successful calibration."""
        return sorted(cid for cid, data in self.couplings.items() if data.status == "success")

    def failed_couplings(self) -> list[str]:
        """Get list of coupling IDs with failed calibration."""
        return sorted(cid for cid, data in self.couplings.items() if data.status == "failed")

    def filter_by_metric(self, metric_name: str, threshold: float) -> list[str]:
        """Get coupling IDs where metric meets threshold.

        Args:
            metric_name: Name of the metric to filter by
            threshold: Minimum value for the metric

        Returns:
            List of coupling IDs with metric >= threshold
        """
        return sorted(
            cid
            for cid, data in self.couplings.items()
            if (value := data.get_metric(metric_name)) is not None and value >= threshold
        )

    def all_couplings(self) -> list[str]:
        """Get all coupling IDs."""
        return sorted(self.couplings.keys())


@dataclass
class FilterResult:
    """Result from a filter step.

    Attributes:
        input_qids: Qubit IDs before filtering
        output_qids: Qubit IDs after filtering
        filter_criteria: Description of filter applied
        excluded_reasons: Why each removed qubit did not pass, read from the source result
    """

    input_qids: list[str] = field(default_factory=list)
    output_qids: list[str] = field(default_factory=list)
    filter_criteria: str = ""
    excluded_reasons: dict[str, str] = field(default_factory=dict)

    @property
    def filtered_out(self) -> list[str]:
        """Qubits that were filtered out."""
        return sorted(set(self.input_qids) - set(self.output_qids))

    @property
    def pass_rate(self) -> float:
        """Percentage of qubits that passed the filter."""
        if not self.input_qids:
            return 0.0
        return len(self.output_qids) / len(self.input_qids)


# =============================================================================
# Builders
# =============================================================================


def build_one_qubit_result(
    raw_results: Mapping[str, object],
    step_id: str,
    extract_metrics: MetricExtractor | None = None,
) -> OneQubitResult:
    """Build a typed result from the target results of a step (qid -> target result), or of
    each stage of a barrier strategy (stage -> qid -> target result).

    A target result always has a ``status``, which tells the two apart; a value that is not
    a dict is skipped.
    """
    targets: dict[str, object] = {}
    for key, value in raw_results.items():
        if isinstance(value, dict):
            targets.update({key: value} if isinstance(value.get("status"), str) else value)
    return OneQubitResult(
        qubits=_target_entries(QubitCalibData, targets, extract_metrics), step_id=step_id
    )


def build_two_qubit_result(
    raw_results: TargetResultsMap,
    step_id: str,
    extract_metrics: MetricExtractor | None = None,
) -> TwoQubitResult:
    """Build a typed result from coupling output (coupling_id -> target result)."""
    return TwoQubitResult(
        couplings=_target_entries(CouplingCalibData, raw_results, extract_metrics),
        step_id=step_id,
    )


def _target_entries(
    data_type: type[_CalibDataT],
    target_results: Mapping[str, object],
    extract_metrics: MetricExtractor | None,
) -> dict[str, _CalibDataT]:
    """Calib data per target; a target result that is not a dict is skipped.

    The calib data keeps each target result as its ``raw`` without copying it.
    """
    entries: dict[str, _CalibDataT] = {}
    for target_id, target_result in target_results.items():
        if isinstance(target_result, dict):
            raw = cast("dict[str, Any]", target_result)
            entries[target_id] = data_type(
                status="success" if raw.get("status") == "success" else "failed",
                metrics=extract_metrics(raw) if extract_metrics is not None else {},
                raw=raw,
            )
    return entries


def step_target_results(
    step: CalibrationSpecStep, ops: Iterable[SessionOpResult]
) -> dict[str, TargetCallSummaryDict]:
    """Each target's result of ``step``, as the step runtime records it: its calls in order,
    a call the engine skipped after a failure of the target's as skipped, and any other
    call that did not succeed as failed with why."""
    planned = step_calls(step)
    by_site: dict[str, dict[str, SessionOpResult]] = {}
    for op in ops:
        by_site.setdefault(op.site, {})[op.call_id] = op
    results: dict[str, TargetCallSummaryDict] = {}
    for site, by_call in by_site.items():
        calls: list[CallResultDict] = []
        failed: str | None = None
        for call in planned:
            op = by_call.get(call.resolved_call_id)
            if op is None:
                continue
            if op.status == "succeeded":
                output = {**op.output, **({"task_id": op.task_id} if op.task_id else {})}
                calls.append(success_entry(call, output))
            elif op.status == "skipped" and failed is not None:
                calls.append(skipped_entry(call, STOPPED_AFTER_FAILURE, failed))
            else:
                error = op.error or f"not run ({op.status})"
                calls.append(failed_entry(call, op.task_id or None, error))
                failed = call.resolved_call_id
        results[site] = summarize_target(calls)
    return results


def step_results(
    *,
    candidate_qids: list[str],
    candidate_couplings: list[str],
    filters: list[FilterResult],
    metadata: dict[str, Any],
    steps: dict[str, OneQubitResult | TwoQubitResult],
    transforms: dict[str, dict[str, Any]],
) -> StepResultsDict:
    """The typed results a finished run returns, omitting empty sections; ``transforms`` has
    each transform step's recorded outcome by its step key, in plan order."""
    results: StepResultsDict = {
        "candidate_qids": candidate_qids,
        "candidate_couplings": candidate_couplings,
    }
    if filters:
        results["filters"] = filters
    if metadata:
        results["metadata"] = metadata
    if steps:
        results["steps"] = steps
    if transforms:
        results["transforms"] = transforms
    return results
