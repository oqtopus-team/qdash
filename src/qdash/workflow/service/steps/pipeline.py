"""Step context and step sequence validation.

This module defines StepContext for sharing state between steps, and the
internal StepSequence that validates the order of a run's steps. A calibration
is described by targets and steps passed to ``CalibrationSession.run``; there
is no separate pipeline object to build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.datamodel.calibration_pipeline import STEP_ID_PATTERN
from qdash.workflow.service.results import FilterResult, OneQubitResult, TwoQubitResult

_STEP_ID = re.compile(STEP_ID_PATTERN)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from qdash.workflow.service.steps.base import Step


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


@dataclass
class StepSequence:
    """A validated sequence of runtime calibration steps (internal).

    StepSequence validates step dependencies at construction time,
    ensuring all required context keys are available before each step runs.
    ``ExecutionRuntime.run_pipeline`` builds one for every run.

    Example:
        sequence = StepSequence([
            OneQubit(tasks=CHECK_1Q_TASKS),
            FilterByStatus(),
            TwoQubit(tasks=FULL_2Q_TASKS),
        ])
        # Raises ValueError if dependencies are not satisfied
    """

    steps: Sequence[Step]

    def __post_init__(self) -> None:
        """Validate step dependencies."""
        self._validate()

    def _validate(self) -> None:
        """Validate step dependencies, step ids, and filter references.

        Raises:
            ValueError: If a step requires context keys that no previous step
                provides, two calibration steps share a step_id, or a filter
                reads a step or call that does not run before it.
        """
        from qdash.workflow.service.steps.base import CalibrationStep
        from qdash.workflow.service.steps.filters import (
            StepReferenceFilter,
            has_one_qubit_result,
        )

        # Initial context always has these available
        available: set[str] = {"candidate_qids", "candidate_couplings"}
        earlier: dict[str, CalibrationStep] = {}
        latest_one_qubit: CalibrationStep | None = None

        for step in self.steps:
            if isinstance(step, StepReferenceFilter):
                step.validate_reference(earlier, latest_one_qubit)
            else:
                missing = step.requires - available
                if missing:
                    raise ValueError(
                        f"Step '{step.name}' requires {step.requires}, "
                        f"but only {available} are available. "
                        f"Missing: {missing}"
                    )

            if isinstance(step, CalibrationStep):
                step_id = step.resolved_step_id
                if not _STEP_ID.match(step_id):
                    raise ValueError(
                        f"step_id {step_id!r} must start with a lowercase letter and use "
                        "lowercase letters, digits and underscores (at most 64)"
                    )
                if step_id in earlier:
                    raise ValueError(
                        f"Two steps use step_id {step_id!r}; set a unique step_id "
                        "on repeated steps so results stay addressable"
                    )
                earlier[step_id] = step
                available.add(step_id)
                if has_one_qubit_result(step):
                    latest_one_qubit = step

            # Add what this step provides
            available.update(step.provides)

    def __iter__(self) -> Iterator[Step]:
        """Iterate over steps."""
        return iter(self.steps)

    def __len__(self) -> int:
        """Return number of steps."""
        return len(self.steps)


def plan_step_keys(steps: Sequence[Step]) -> list[str]:
    """The identifier of each step occurrence, as recorded in its Execution's ``step_key``.

    A calibration step keeps its ``step_id``; a transform step is named after itself, with
    its 1-based position appended when the name repeats (see
    :func:`qdash.datamodel.step_record.step_keys`).
    """
    from qdash.datamodel.step_record import step_keys
    from qdash.workflow.service.steps.base import CalibrationStep

    return step_keys(
        [
            (step.name, step.resolved_step_id if isinstance(step, CalibrationStep) else None)
            for step in steps
        ]
    )


Pipeline = StepSequence
"""Deprecated name of :class:`StepSequence`; a calibration needs no pipeline object."""
