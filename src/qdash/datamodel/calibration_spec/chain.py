"""The one step-chain check shared by the spec validator and the worker's step sequence.

A calibration's steps must run in an order where each step finds what it needs: every
context key a step requires is provided by an earlier step, calibration step ids are
well formed and unique, a filter reads an earlier step with per-qubit results (and,
when it names one, a call that step runs), and a two-qubit step's ``targets_from`` names an
earlier two-qubit step that plans its couplings (not one in manual rounds). The API validates a
:class:`~qdash.datamodel.calibration_spec.CalibrationSpec` and the worker validates the
``Step`` objects it built from it; both describe their steps as :class:`StepChainItem`
values and run :func:`check_step_chain`, so the two can never disagree on a rule. Each
caller words the problems in its own terms.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from qdash.datamodel.calibration_spec.catalog import INITIAL_CONTEXT_KEYS
from qdash.datamodel.calibration_spec.defaults import STEP_ID_PATTERN

if TYPE_CHECKING:
    from collections.abc import Sequence

_STEP_ID = re.compile(STEP_ID_PATTERN)

StepChainProblemKind = Literal[
    "missing_requires",
    "no_one_qubit_source",
    "unknown_step",
    "no_qubit_result",
    "unknown_call",
    "no_step_metric",
    "invalid_step_id",
    "duplicate_step_id",
    "invalid_targets_from",
]


@dataclass(frozen=True)
class FilterReference:
    """What a filter reads: the step it names (``None``: the latest earlier one-qubit
    step), the call it names, and, for a metric filter, the metric."""

    step: str | None = None
    call_id: str | None = None
    metric: str | None = None
    """Read from the step's own metrics when no call is named (a metric filter only)."""


@dataclass(frozen=True)
class StepChainItem:
    """One step as the chain check sees it.

    ``step_id`` is set for a calibration step only. ``requires`` must all be provided by
    earlier steps; a filter (``reference`` set) is checked by what it reads instead.
    ``provides`` excludes the step's own ``step_id``, which every calibration step adds.
    """

    type: str
    name: str
    step_id: str | None = None
    requires: frozenset[str] = frozenset()
    provides: frozenset[str] = frozenset()
    one_qubit_result: bool = False
    call_ids: tuple[str, ...] = ()
    step_metrics: tuple[str, ...] = ()
    reference: FilterReference | None = None
    targets_from: str | None = None
    """The earlier two-qubit step whose planned couplings this step reuses."""
    manual_rounds: bool = False
    """Whether the step runs manual rounds, so it plans no targets another step can reuse."""


@dataclass(frozen=True)
class StepChainProblem:
    """One broken rule at step ``index`` (1-based) of the chain.

    ``source`` is the step a filter reads, once found; ``source_id`` the step id it
    looked for. ``earlier`` lists the calibration step ids before the step, in order;
    ``available`` the context keys it could use and ``missing`` those it lacks.
    ``first_index`` is the step that already uses a repeated ``step_id``.
    """

    kind: StepChainProblemKind
    index: int
    item: StepChainItem
    source: StepChainItem | None = None
    source_id: str | None = None
    earlier: tuple[str, ...] = ()
    available: frozenset[str] = frozenset()
    missing: frozenset[str] = frozenset()
    first_index: int | None = None


@dataclass(frozen=True)
class StepChainCheck:
    """The problems of a chain, in step order, and the step each filter reads.

    ``sources`` maps a filter's 1-based index to the ``step_id`` of the step it reads,
    for every filter whose step was found.
    """

    problems: tuple[StepChainProblem, ...] = ()
    sources: dict[int, str] = field(default_factory=dict)


def check_step_chain(items: Sequence[StepChainItem]) -> StepChainCheck:
    """Check that ``items`` can run in order (see the module docstring).

    Every problem is reported, in step order; a step's own problems come in the order
    requirements or reference, ``step_id`` format, ``step_id`` uniqueness. A repeated
    ``step_id`` keeps naming its first step.
    """
    problems: list[StepChainProblem] = []
    sources: dict[int, str] = {}
    available: set[str] = set(INITIAL_CONTEXT_KEYS)
    earlier: dict[str, tuple[int, StepChainItem]] = {}
    latest_one_qubit: str | None = None
    for index, item in enumerate(items, start=1):
        if item.reference is not None:
            problem, source_id = _reference_problem(
                index, item, item.reference, earlier, latest_one_qubit
            )
            if source_id is not None:
                sources[index] = source_id
            if problem is not None:
                problems.append(problem)
        elif missing := item.requires - available:
            problems.append(
                StepChainProblem(
                    "missing_requires",
                    index,
                    item,
                    available=frozenset(available),
                    missing=frozenset(missing),
                )
            )
        if item.targets_from is not None:
            found = earlier.get(item.targets_from)
            if found is None or found[1].type != item.type or found[1].manual_rounds:
                problems.append(
                    StepChainProblem(
                        "invalid_targets_from",
                        index,
                        item,
                        source=found[1] if found is not None else None,
                        source_id=item.targets_from,
                        earlier=tuple(earlier),
                    )
                )
        own_id = item.step_id
        if own_id is not None:
            if not _STEP_ID.fullmatch(own_id):
                problems.append(StepChainProblem("invalid_step_id", index, item))
            if own_id in earlier:
                problems.append(
                    StepChainProblem(
                        "duplicate_step_id", index, item, first_index=earlier[own_id][0]
                    )
                )
            else:
                earlier[own_id] = (index, item)
                if item.one_qubit_result:
                    latest_one_qubit = own_id
            available.add(own_id)
        available |= item.provides
    return StepChainCheck(tuple(problems), sources)


def _reference_problem(
    index: int,
    item: StepChainItem,
    reference: FilterReference,
    earlier: dict[str, tuple[int, StepChainItem]],
    latest_one_qubit: str | None,
) -> tuple[StepChainProblem | None, str | None]:
    """The problem with what a filter reads, if any, and the id of the step it reads."""
    if reference.step is None:
        if latest_one_qubit is None:
            return StepChainProblem("no_one_qubit_source", index, item), None
        source_id = latest_one_qubit
    else:
        source_id = reference.step
    found = earlier.get(source_id)
    if found is None:
        problem = StepChainProblem(
            "unknown_step", index, item, source_id=source_id, earlier=tuple(earlier)
        )
        return problem, None
    source = found[1]

    def problem(kind: StepChainProblemKind) -> StepChainProblem:
        return StepChainProblem(kind, index, item, source=source, source_id=source_id)

    if not source.one_qubit_result:
        return problem("no_qubit_result"), source_id
    if reference.call_id is not None:
        if reference.call_id not in source.call_ids:
            return problem("unknown_call"), source_id
        return None, source_id
    if reference.metric is not None and reference.metric not in source.step_metrics:
        return problem("no_step_metric"), source_id
    return None, source_id
