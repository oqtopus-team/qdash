"""Shapes of the per-call results the step runtime's barriers build and return.

A barrier returns, per target, the ordered results of the step's calls (see
:mod:`qdash.workflow.execution.barriers.call_results`). These results cross Prefect task and
Dask process boundaries as plain dicts, so they are described here as ``TypedDict`` shapes
instead of models: the runtime value stays the same dict.

Optional keys are omitted, never set to ``None``, when they have no value. They are
declared in a ``total=False`` subclass of a private base holding the required keys
rather than with ``NotRequired``: under postponed annotations Python 3.11 does not see
a string ``NotRequired`` and would report every key as required.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

CallStatus = Literal["success", "failed", "skipped"]
TargetStatus = Literal["success", "failed"]
SkipReason = Literal["not_mux_representative", "stopped_after_failure"]


class _SuccessCallResultRequiredDict(TypedDict):
    call_id: str
    name: str
    status: Literal["success"]
    output: dict[str, Any]


class SuccessCallResultDict(_SuccessCallResultRequiredDict, total=False):
    """A call that ran: its task's output parameters, without the result envelope."""

    task_id: str


class _FailedCallResultRequiredDict(TypedDict):
    call_id: str
    name: str
    status: Literal["failed"]
    error: str


class FailedCallResultDict(_FailedCallResultRequiredDict, total=False):
    """A call that raised or returned a failed status.

    ``error_details`` holds the traceback of a raised exception; a batch call that
    returned a failed status for one target has none.
    """

    task_id: str
    error_details: str


class _SkippedCallResultRequiredDict(TypedDict):
    call_id: str
    name: str
    status: Literal["skipped"]
    reason: SkipReason


class SkippedCallResultDict(_SkippedCallResultRequiredDict, total=False):
    """A call the target did not run; ``after_call_id`` names the failed call that stopped it."""

    after_call_id: str


CallResultDict = SuccessCallResultDict | FailedCallResultDict | SkippedCallResultDict
"""One call's entry in a target's result, discriminated by ``status``."""


class _TargetCallSummaryRequiredDict(TypedDict):
    status: TargetStatus
    calls: list[CallResultDict]


class TargetCallSummaryDict(_TargetCallSummaryRequiredDict, total=False):
    """One target's result: its calls in plan order and the overall status.

    ``error`` joins the failed calls' errors; ``error_details`` their tracebacks.
    Both are omitted when no call failed.
    """

    error: str
    error_details: str


TargetResultsMap = dict[str, TargetCallSummaryDict]
"""Target ID (qubit or coupling) to that target's result."""

StageResultsMap = dict[str, TargetResultsMap]
"""Stage key (such as ``Box_A``, ``round_1`` or ``step_0``) to the results of its targets.

One-qubit strategies, schedules and manual rounds return this shape; the stage keys
are labels for the execution history, and results are built from the targets inside.
"""
