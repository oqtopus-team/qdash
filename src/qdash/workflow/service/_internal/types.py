"""Shapes of the dicts the internal calibration runners build and return.

Step runners return, per target, the ordered results of the step's calls (see
:mod:`qdash.workflow.service._internal.call_runner`). These results cross Prefect
task and Dask process boundaries as plain dicts, so they are described here as
``TypedDict`` shapes instead of models: the runtime value stays the same dict. The
owner runtime's pipeline results, Execution note entries and GitHub push results are
described the same way.

Keys marked ``NotRequired`` are omitted, never set to ``None``, when they have no
value. Nothing here is a Prefect flow parameter, so pydantic never validates these
shapes and ``typing.TypedDict`` is enough on Python 3.11.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

# Imported at runtime so ``typing.get_type_hints`` resolves PipelineResultsDict.
from qdash.workflow.service.results import (  # noqa: TC001
    FilterResult,
    OneQubitResult,
    TwoQubitResult,
)

CallStatus = Literal["success", "failed", "skipped"]
TargetStatus = Literal["success", "failed"]
SkipReason = Literal["not_mux_representative", "stopped_after_failure"]


class SuccessCallResultDict(TypedDict):
    """A call that ran: its task's output parameters, without the result envelope."""

    call_id: str
    name: str
    status: Literal["success"]
    task_id: NotRequired[str]
    output: dict[str, Any]


class FailedCallResultDict(TypedDict):
    """A call that raised or returned a failed status.

    ``error_details`` holds the traceback of a raised exception; a batch call that
    returned a failed status for one target has none.
    """

    call_id: str
    name: str
    status: Literal["failed"]
    task_id: NotRequired[str]
    error: str
    error_details: NotRequired[str]


class SkippedCallResultDict(TypedDict):
    """A call the target did not run; ``after_call_id`` names the failed call that stopped it."""

    call_id: str
    name: str
    status: Literal["skipped"]
    reason: SkipReason
    after_call_id: NotRequired[str]


CallResultDict = SuccessCallResultDict | FailedCallResultDict | SkippedCallResultDict
"""One call's entry in a target's result, discriminated by ``status``."""


class TargetCallSummaryDict(TypedDict):
    """One target's result: its calls in plan order and the overall status.

    ``error`` joins the failed calls' errors; ``error_details`` their tracebacks.
    Both are omitted when no call failed.
    """

    status: TargetStatus
    calls: list[CallResultDict]
    error: NotRequired[str]
    error_details: NotRequired[str]


TargetResultsMap = dict[str, TargetCallSummaryDict]
"""Target ID (qubit or coupling) to that target's result."""


class PlannedStepDict(TypedDict):
    """One step of the recorded calibration plan.

    A calibration step carries ``step_id``, ``continue_on_failure`` and ``calls``; a
    transform step carries ``reference`` when it names a step, call, metric or threshold.
    """

    index: int
    name: str
    type: str
    kind: Literal["calibration", "transform"]
    step_id: NotRequired[str]
    continue_on_failure: NotRequired[bool]
    calls: NotRequired[list[dict[str, Any]]]
    reference: NotRequired[dict[str, Any]]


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


class _PipelineCandidatesDict(TypedDict):
    """The candidates every finished pipeline returns."""

    candidate_qids: list[str]
    candidate_couplings: list[str]


class PipelineResultsDict(_PipelineCandidatesDict, total=False):
    """What a finished pipeline returns.

    The step sections are omitted, never set to ``None`` or left empty, when no step
    filled them. ``steps`` maps each calibration step's ``step_id`` to its typed result
    and ``transforms`` each transform step's key to its recorded outcome, in plan order.

    The optional sections use ``total=False`` instead of ``NotRequired``: under
    postponed annotations Python 3.11 does not see a string ``NotRequired`` and would
    report every key as required.
    """

    one_qubit_check: OneQubitResult
    one_qubit_fine_tune: OneQubitResult
    two_qubit: TwoQubitResult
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
    props: str | dict[str, Any]
    params: str | dict[str, Any]
    all_params: str | dict[str, Any]
    error: str
