"""Filter steps for calibration pipelines.

This module defines transform steps that filter candidate qubits:
- FilterByMetric: Filter by a named metric threshold
- FilterByStatus: Filter by calibration success status

Which result a filter reads:

* The source step is ``step`` when set, else the latest ``OneQubit`` or
  ``BringUp`` step before the filter. One must run before the filter.
* With ``call_id``: that one call of the source step. A qubit passes only when
  the call succeeded on it (and, for ``FilterByMetric``, its output parameter
  ``metric`` meets the threshold). A failed, skipped, or missing call removes
  the qubit; another call of the same task is never used instead.
* Without ``call_id``: the source step's per-qubit status, or its step-level
  metrics for ``FilterByMetric``. Only ``BringUp`` derives step-level metrics;
  read a ``OneQubit`` step's values through ``call_id``.

Status here is completion and acceptance of the step's own calls in this run,
not the latest value stored in the calibration database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.step_record import ExcludedTarget, TransformStepRecord
from qdash.workflow.service.results import (
    FilterResult,
    OneQubitResult,
    QubitCalibData,
    normalize_metric_value,
)
from qdash.workflow.service.steps.base import CandidateSnapshot, TransformStep

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service.steps.base import CalibrationStep
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash.workflow.service.targets import Target

_ONE_QUBIT_STEP_TYPES = frozenset({"BringUp", "OneQubit"})


def has_one_qubit_result(step: CalibrationStep) -> bool:
    """Whether a filter can read the step's per-qubit result."""
    return type(step).__name__ in _ONE_QUBIT_STEP_TYPES


@dataclass
class StepReferenceFilter(TransformStep):
    """Shared selection of the result a filter reads (see the module docstring)."""

    step: str | None = field(default=None, kw_only=True)
    call_id: str | None = field(default=None, kw_only=True)
    # The step_id the last execute read, for result_record.
    _read_step: str | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def references_step(self) -> bool:
        """Whether the filter names its source step or call instead of the default."""
        return self.step is not None or self.call_id is not None

    @property
    @override
    def requires(self) -> set[str]:
        """The named step; without one, the latest earlier one-qubit step (checked apart)."""
        return {self.step} if self.step is not None else set()

    @property
    @override
    def provides(self) -> set[str]:
        return {"candidate_qids"}

    def _source_label(self) -> str:
        source = self.step if self.step is not None else "latest one-qubit step"
        if self.call_id is None:
            return f"step {source}" if self.step is not None else source
        return f"{source}.{self.call_id}"

    def validate_reference(
        self,
        earlier: Mapping[str, CalibrationStep],
        latest_one_qubit: CalibrationStep | None = None,
    ) -> None:
        """Raise if the step or call the filter reads does not run before it.

        ``latest_one_qubit`` is the latest earlier OneQubit or BringUp step, which a
        filter without ``step`` reads.
        """
        if self.step is None:
            if latest_one_qubit is None:
                raise ValueError(
                    f"{self.name}: reads the latest earlier OneQubit or BringUp step, but none "
                    "runs before it; add one before the filter or set step"
                )
            target = latest_one_qubit
        else:
            found = earlier.get(self.step)
            if found is None:
                known = ", ".join(earlier) or "none"
                raise ValueError(
                    f"{self.name}: step {self.step!r} is not an earlier step (earlier: {known})"
                )
            target = found
        if not has_one_qubit_result(target):
            raise ValueError(
                f"{self.name}: step {target.resolved_step_id!r} is a {type(target).__name__}, "
                "which has no per-qubit result"
            )
        if self.call_id is not None:
            call_ids = [call.resolved_call_id for call in target.calls()]
            if self.call_id not in call_ids:
                raise ValueError(
                    f"{self.name}: step {target.resolved_step_id!r} has no call "
                    f"{self.call_id!r} (calls: {', '.join(call_ids)})"
                )
        self._validate_step_level(target)

    def _validate_step_level(self, target: CalibrationStep) -> None:
        """Hook for checks that depend on the filter kind."""

    def _exclusion_reason(self, result: OneQubitResult, qid: str) -> str:
        """Why ``qid`` did not pass, read from the same result the filter selected with."""
        data = result.get_qubit(qid)
        if data is None:
            return f"no result from {self._source_label()}"
        if self.call_id is not None:
            call = data.call(self.call_id)
            if call is None:
                return f"call {self.call_id} has no result"
            if call.status != "success":
                return f"call {self.call_id} {call.status}"
        return self._value_reason(data)

    def _value_reason(self, data: QubitCalibData) -> str:
        """The reason once the source result exists; filters override it."""
        return "did not meet the filter criteria"

    def _excluded_reasons(
        self, result: OneQubitResult, input_qids: list[str], output_qids: list[str]
    ) -> dict[str, str]:
        kept = set(output_qids)
        return {qid: self._exclusion_reason(result, qid) for qid in input_qids if qid not in kept}

    @override
    def result_record(self, before: CandidateSnapshot, ctx: StepContext) -> TransformStepRecord:
        """The candidates kept, each one removed with its reason, and the source read."""
        record = super().result_record(before, ctx)
        applied = (
            ctx.filters[before.filter_count] if len(ctx.filters) > before.filter_count else None
        )
        update: dict[str, object] = {
            "kind": "filter",
            "source_step": self._read_step or self.step,
            "source_call_id": self.call_id,
            "source_found": applied is not None,
        }
        if applied is None:
            update["message"] = "No one-qubit result to filter by; every candidate was kept"
        else:
            update["criteria"] = applied.filter_criteria
            update["excluded"] = [
                ExcludedTarget(target=qid, reason=reason)
                for qid, reason in applied.excluded_reasons.items()
            ]
        return record.model_copy(update=update)

    def _source(self, ctx: StepContext) -> OneQubitResult | None:
        if self.step is None:
            latest = ctx.get_latest_one_qubit_result()
            self._read_step = latest.step_id if latest is not None else None
            return latest
        self._read_step = self.step
        result = ctx.get_step_result(self.step)
        if result is None:
            # The step ran but produced nothing (e.g. no candidates): nothing passes.
            return OneQubitResult(step_id=self.step)
        if not isinstance(result, OneQubitResult):
            raise TypeError(f"{self.name}: step {self.step!r} has no per-qubit result")
        return result


@dataclass
class FilterByMetric(StepReferenceFilter):
    """Filter qubits by a named metric threshold.

    This step filters `ctx.candidate_qids` to the qubits whose metric from the
    selected result meets the threshold. With ``call_id`` the metric is an
    output parameter of that call (e.g. ``"t2_star"`` of a ``CheckRamsey`` call).

    Requires: the referenced step, else an earlier OneQubit or BringUp step
    Provides: filter result appended to ctx.filters
    """

    metric: str = "x90_fidelity"
    threshold: float = 0.9

    @property
    @override
    def name(self) -> str:
        return f"filter_by_{self.metric}"

    @override
    def _value_reason(self, data: QubitCalibData) -> str:
        if self.call_id is not None:
            call = data.call(self.call_id)
            raw = call.output.get(self.metric) if call is not None else None
            value = normalize_metric_value(raw)
            missing = f"output {self.metric} of call {self.call_id} is missing"
        else:
            value = data.get_metric(self.metric)
            missing = f"metric {self.metric} is missing"
        if value is None:
            return missing
        if not value >= self.threshold:
            return f"{self.metric} = {value:g} < {self.threshold:g}"
        return super()._value_reason(data)

    @override
    def result_record(self, before: CandidateSnapshot, ctx: StepContext) -> TransformStepRecord:
        return (
            super()
            .result_record(before, ctx)
            .model_copy(update={"metric": self.metric, "threshold": self.threshold})
        )

    @override
    def _validate_step_level(self, target: CalibrationStep) -> None:
        if self.call_id is not None:
            return
        metrics = getattr(target, "step_metrics", ())
        if self.metric not in metrics:
            derived = ", ".join(metrics) or "none"
            raise ValueError(
                f"{self.name}: step {target.resolved_step_id!r} derives the metrics {derived}; "
                f"set call_id to read an output parameter of one of its calls, e.g. "
                'call_id="X90InterleavedRandomizedBenchmarking", metric="x90_gate_fidelity"'
            )

    @override
    def execute(
        self,
        session: ExecutionRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Filter candidate qubits by metric threshold."""
        logger = get_run_logger()

        result = self._source(ctx)
        if result is None:
            logger.warning("[%s] No 1-qubit results found, keeping all candidates", self.name)
            return ctx

        input_qids = ctx.candidate_qids.copy()
        if self.call_id is not None:
            output_qids = result.filter_by_call_metric(self.call_id, self.metric, self.threshold)
        else:
            output_qids = result.filter_by_metric(self.metric, self.threshold)

        # Intersect with current candidates
        output_qids = sorted(set(output_qids) & set(input_qids))

        criteria = f"{self._source_label()}: {self.metric} >= {self.threshold}"
        logger.info(
            "[%s] Filtered %s -> %s (%s)", self.name, len(input_qids), len(output_qids), criteria
        )

        ctx.candidate_qids = output_qids
        ctx.filters.append(
            FilterResult(
                input_qids=input_qids,
                output_qids=output_qids,
                filter_criteria=(
                    criteria if self.references_step else f"{self.metric} >= {self.threshold}"
                ),
                excluded_reasons=self._excluded_reasons(result, input_qids, output_qids),
            )
        )
        return ctx


@dataclass
class FilterByStatus(StepReferenceFilter):
    """Filter qubits by calibration status.

    Keeps only qubits whose selected step (or call) succeeded.

    Requires: the referenced step, else an earlier OneQubit or BringUp step
    Provides: candidate_qids
    """

    @property
    @override
    def name(self) -> str:
        return "filter_by_status"

    @override
    def _value_reason(self, data: QubitCalibData) -> str:
        if self.call_id is None and data.status != "success":
            return f"{self._source_label()} {data.status}"
        return super()._value_reason(data)

    @override
    def execute(
        self,
        session: ExecutionRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Filter candidate qubits by success status."""
        logger = get_run_logger()

        result = self._source(ctx)
        if result is None:
            logger.warning("[%s] No 1-qubit results found", self.name)
            return ctx

        input_qids = ctx.candidate_qids.copy()
        if self.call_id is not None:
            output_qids = result.call_succeeded_qids(self.call_id)
        else:
            output_qids = result.successful_qids()

        # Intersect with current candidates
        output_qids = sorted(set(output_qids) & set(input_qids))

        logger.info(
            "[%s] Filtered %s -> %s qubits (%s)",
            self.name,
            len(input_qids),
            len(output_qids),
            self._source_label(),
        )

        ctx.candidate_qids = output_qids
        ctx.filters.append(
            FilterResult(
                input_qids=input_qids,
                output_qids=output_qids,
                filter_criteria=(
                    f"{self._source_label()}: status == success"
                    if self.references_step
                    else "status == success"
                ),
                excluded_reasons=self._excluded_reasons(result, input_qids, output_qids),
            )
        )
        return ctx
