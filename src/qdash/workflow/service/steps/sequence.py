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
    StepChainProblem,
    check_step_chain,
)
from qdash.workflow.service.steps.context import StepContext

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from qdash.workflow.service.steps.base import Step

__all__ = ["StepContext", "StepSequence", "chain_item", "plan_step_keys"]


@dataclass
class StepSequence:
    """A validated sequence of runtime calibration steps (internal).

    StepSequence validates step dependencies at construction time,
    ensuring all required context keys are available before each step runs.
    ``v2_service_runner.run_spec_steps`` builds one for every run.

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
            raise ValueError(_chain_error(check.problems[0]))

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


def chain_item(step: Step) -> StepChainItem:
    """``step`` as the shared step-chain check sees it."""
    from qdash.workflow.service.steps.base import CalibrationStep
    from qdash.workflow.service.steps.filters import (
        FilterByMetric,
        StepReferenceFilter,
        has_one_qubit_result,
    )
    from qdash.workflow.service.steps.one_qubit import OneQubit
    from qdash.workflow.service.steps.two_qubit import TwoQubit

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


def _chain_error(problem: StepChainProblem) -> str:
    """``problem`` worded for a flow author, naming steps by name."""
    item, source = problem.item, problem.source
    reference = item.reference or FilterReference()
    source_id = problem.source_id
    match problem.kind:
        case "missing_requires":
            return (
                f"Step '{item.name}' requires {set(item.requires)}, "
                f"but only {set(problem.available)} are available. "
                f"Missing: {set(problem.missing)}"
            )
        case "no_one_qubit_source":
            return (
                f"{item.name}: reads the latest earlier OneQubit or BringUp step, but none "
                "runs before it; add one before the filter or set step"
            )
        case "unknown_step":
            known = ", ".join(problem.earlier) or "none"
            return f"{item.name}: step {source_id!r} is not an earlier step (earlier: {known})"
        case "no_qubit_result":
            kind = source.type if source is not None else "step"
            return f"{item.name}: step {source_id!r} is a {kind}, which has no per-qubit result"
        case "unknown_call":
            calls = ", ".join(source.call_ids) if source is not None else ""
            return (
                f"{item.name}: step {source_id!r} has no call {reference.call_id!r} "
                f"(calls: {calls})"
            )
        case "no_step_metric":
            derived = ", ".join(source.step_metrics) if source is not None else ""
            return (
                f"{item.name}: step {source_id!r} derives the metrics {derived or 'none'}; "
                "set call_id to read an output parameter of one of its calls, e.g. "
                'call_id="X90InterleavedRandomizedBenchmarking", metric="x90_gate_fidelity"'
            )
        case "invalid_step_id":
            return (
                f"step_id {item.step_id!r} must start with a lowercase letter and use "
                "lowercase letters, digits and underscores (at most 64)"
            )
        case "duplicate_step_id":
            return (
                f"Two steps use step_id {item.step_id!r}; set a unique step_id "
                "on repeated steps so results stay addressable"
            )
        case "invalid_targets_from":
            known = ", ".join(problem.earlier) or "none"
            return (
                f"{item.name}: targets_from {source_id!r} is not an earlier {item.type} step "
                f"(earlier: {known})"
            )
