"""The context calibration steps share and accumulate results in."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from qdash.workflow.service.results import FilterResult, OneQubitResult, TwoQubitResult


@dataclass
class StepContext:
    """Context shared between steps in a calibration pipeline.

    This context is passed through all steps and accumulates typed results.
    Filter steps modify `candidate_qids` to affect subsequent steps.

    Attributes:
        filters: List of filter results applied
        candidate_qids: Current list of candidate qubit IDs (can be filtered)
        candidate_couplings: Current list of candidate coupling IDs
        metadata: Additional metadata for the pipeline run
        step_results: Every calibration step's result by step_id, in execution order
    """

    filters: list[FilterResult] = field(default_factory=list)

    # Candidate tracking
    candidate_qids: list[str] = field(default_factory=list)
    candidate_couplings: list[str] = field(default_factory=list)

    # Generic storage
    metadata: dict[str, Any] = field(default_factory=dict)

    # Every calibration step's result by step_id, in execution order
    step_results: dict[str, OneQubitResult | TwoQubitResult] = field(default_factory=dict)

    def get_latest_one_qubit_result(self) -> OneQubitResult | None:
        """The result of the latest OneQubit or BringUp step; a filter without step reads it."""
        return next(
            (
                result
                for result in reversed(self.step_results.values())
                if isinstance(result, OneQubitResult)
            ),
            None,
        )

    def get_latest_two_qubit_result(self) -> TwoQubitResult | None:
        """The result of the latest TwoQubit step, or None if none has run."""
        return next(
            (
                result
                for result in reversed(self.step_results.values())
                if isinstance(result, TwoQubitResult)
            ),
            None,
        )

    def record_step_result(self, step_id: str, result: OneQubitResult | TwoQubitResult) -> None:
        """Keep a calibration step's result for explicit references by step_id."""
        self.step_results[step_id] = result

    def get_step_result(self, step_id: str) -> OneQubitResult | TwoQubitResult | None:
        """The result of the step with this step_id, or None if it has not run."""
        return self.step_results.get(step_id)
