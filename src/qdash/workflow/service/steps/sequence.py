"""Step context and step sequence validation.

This module defines StepContext for sharing state between steps, and the
internal StepSequence that validates the order of a run's steps. A calibration
is described by targets and steps passed to ``CalibrationSession.run``; there
is no separate object to build.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.datamodel.calibration_spec import (
    FilterReference,
    StepChainItem,
    check_step_chain,
    step_chain_error,
)
from qdash.datamodel.step_record import step_keys
from qdash.workflow.service.steps.base import CalibrationStep
from qdash.workflow.service.steps.context import StepContext
from qdash.workflow.service.steps.filters import (
    FilterByMetric,
    StepReferenceFilter,
    has_one_qubit_result,
)
from qdash.workflow.service.steps.one_qubit import OneQubit
from qdash.workflow.service.steps.two_qubit import TwoQubit

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from qdash.workflow.service.steps.base import Step

__all__ = ["StepContext", "StepSequence", "chain_item", "plan_step_keys"]


@dataclass
class StepSequence:
    """A validated sequence of runtime calibration steps (internal).

    StepSequence validates step dependencies at construction time,
    ensuring all required context keys are available before each step runs.
    Direct callers constructing runtime step lists use it to validate the step chain
    with the same rules :class:`~qdash.datamodel.calibration_spec.CalibrationSpec` applies.

    Example:
        sequence = StepSequence([
            OneQubit(tasks=[TaskCall(name="CheckRabi")]),
            FilterByStatus(),
            TwoQubit(tasks=[TaskCall(name="CheckCrossResonance")]),
        ])
        # Raises ValueError if dependencies are not satisfied
    """

    steps: Sequence[Step]

    def __post_init__(self) -> None:
        """Validate step dependencies."""
        self._validate()

    def _validate(self) -> None:
        """Validate step dependencies, step ids, and filter references.

        The rules are the spec validator's (:func:`~qdash.datamodel.calibration_spec.check_step_chain`);
        the first broken one is raised.

        Raises:
            ValueError: If a step requires context keys that no previous step
                provides, a step_id is malformed, two calibration steps share a step_id,
                or a filter reads a step or call that does not run before it.
        """
        check = check_step_chain([chain_item(step) for step in self.steps])
        if check.problems:
            raise ValueError(step_chain_error(check.problems[0]))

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
    return step_keys(
        [
            (step.name, step.resolved_step_id if isinstance(step, CalibrationStep) else None)
            for step in steps
        ]
    )


def chain_item(step: Step) -> StepChainItem:
    """``step`` as the shared step-chain check sees it."""
    reference = None
    if isinstance(step, StepReferenceFilter):
        metric = step.metric if isinstance(step, FilterByMetric) else None
        reference = FilterReference(step.step, step.call_id, metric)
    if not isinstance(step, CalibrationStep):
        return StepChainItem(
            type=type(step).__name__,
            name=step.name,
            requires=frozenset(step.requires),
            provides=frozenset(step.provides),
            reference=reference,
        )
    return StepChainItem(
        type=type(step).__name__,
        name=step.name,
        step_id=step.resolved_step_id,
        requires=frozenset(step.requires),
        provides=frozenset(step.provides),
        one_qubit_result=has_one_qubit_result(step),
        call_ids=tuple(call.resolved_call_id for call in step.calls()),
        step_metrics=tuple(step.step_metrics),
        reference=reference,
        manual_rounds=isinstance(step, OneQubit | TwoQubit) and step.execution_mode == "manual",
    )
