"""What a run launch returns and what it records about the stored plan it carries out."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class RunDispatch:
    """What a run launch returned: the stored response, the run, and its session if any."""

    # The launch's API response as JSON, replayed as stored to a retry.
    response: dict[str, Any]
    run_id: str
    replayed: bool
    calibration_session_id: str | None = None


# Earlier name, kept for callers that still use it.
PipelineDispatch = RunDispatch


@dataclass(frozen=True)
class RecordedPlan:
    """The stored plan a run carries out, recorded on the run for its audit."""

    plan_id: str
    review_digest: str
    review: Mapping[str, Any]


class RunProvenance(TypedDict, total=False):
    """The plan fields of a ``RunDocument``; empty for a run of a spec."""

    plan_id: str
    review_digest: str
    approved_plan: dict[str, Any]


def run_provenance(plan: RecordedPlan | None) -> RunProvenance:
    """The fields a run records about its stored plan, or none without one."""
    if plan is None:
        return {}
    return {
        "plan_id": plan.plan_id,
        "review_digest": plan.review_digest,
        "approved_plan": dict(plan.review),
    }
