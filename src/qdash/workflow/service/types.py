"""Shapes of the dicts the owner runtime builds: the calibration plan, its step results,
Execution note entries and GitHub push results.

They are plain dicts that cross process boundaries, described as ``TypedDict`` shapes
instead of models: the runtime value stays the same dict. The per-call results of the
step runtime's barriers are in :mod:`qdash.workflow.execution.call_types`.

Optional keys are omitted, never set to ``None``, when they have no value. They are
declared in a ``total=False`` subclass of a private base holding the required keys
rather than with ``NotRequired``: under postponed annotations Python 3.11 does not see
a string ``NotRequired`` and would report every key as required. Nothing here is a
Prefect flow parameter, so pydantic never validates these shapes and
``typing.TypedDict`` is enough on Python 3.11.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

# Imported at runtime so ``typing.get_type_hints`` resolves StepResultsDict.
from qdash.workflow.service.results import (  # noqa: TC001
    FilterResult,
    OneQubitResult,
    TwoQubitResult,
)


class _PlannedStepRequiredDict(TypedDict):
    index: int
    name: str
    type: str
    kind: Literal["calibration", "filter", "transform", "barrier"]


class PlannedStepDict(_PlannedStepRequiredDict, total=False):
    """One step of the recorded calibration plan.

    A calibration step carries ``step_id``, ``continue_on_failure`` and ``calls``, a named
    barrier its ``step_id``, and a filter ``reference``: the step, call, metric or threshold
    it names.
    """

    step_id: str
    continue_on_failure: bool
    calls: list[dict[str, Any]]
    reference: dict[str, Any]


class PlanContentDict(TypedDict):
    """The calibration plan's content: what its digest is computed over."""

    steps: list[PlannedStepDict]
    task_parameters: dict[str, dict[str, Any]]
    default_run_parameters: dict[str, Any]


class CalibrationPlanDict(PlanContentDict):
    """The validated plan recorded in every step Execution's note.

    ``digest`` identifies this plan version on every task result
    (``invocation.plan_digest``). The runtime dict lists it before the content keys.
    """

    digest: str


class HardwareReservationNoteDict(TypedDict):
    """The hardware reservation an owner Execution records in its note."""

    chip_id: str
    resources: list[str]
    exclusive: bool


class _StepCandidatesDict(TypedDict):
    """The candidates every finished run returns."""

    candidate_qids: list[str]
    candidate_couplings: list[str]


class StepResultsDict(_StepCandidatesDict, total=False):
    """What a finished run returns.

    The step sections are omitted, never set to ``None`` or left empty, when no step
    filled them. ``steps`` maps each calibration step's ``step_id`` to its typed result
    and ``transforms`` each transform step's key to its recorded outcome, in plan order.
    """

    filters: list[FilterResult]
    metadata: dict[str, Any]
    steps: dict[str, OneQubitResult | TwoQubitResult]
    transforms: dict[str, dict[str, Any]]


class GitHubPushResultsDict(TypedDict, total=False):
    """The outcome of a GitHub push, by pushed file type.

    Each pushed file type maps to its commit SHA, a status or ``"Error: ..."`` message,
    or a dict with ``commit`` or ``error``. ``error`` alone reports a push that raised
    before any file type was recorded.
    """

    calib_note: str | dict[str, Any]
    all_params: str | dict[str, Any]
    error: str
