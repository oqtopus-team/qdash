"""API schemas for a calibration run's workflow: its planned segments and what each one did."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from qdash.api.schemas.execution import FilterResultSummary, StepTaskCounts
from qdash.datamodel.calibration_spec.graph import (  # noqa: TC001 - pydantic field types
    BarrierMode,
    ControlEdgeReason,
    StepCondition,
    StepKind,
)

MAX_OVERVIEW_SAMPLES = 8
"""Targets, batch hints, or exclusion reasons a summary names; the counts cover every one."""


class TargetPlanSummaryView(BaseModel):
    """What a step's planner selected, as its execution recorded it before the step ran."""

    planner: str | None = Field(default=None, description="The planner, when it named itself")
    selected_count: int
    sample_selected: list[str] = Field(
        default_factory=list, description="The first selected targets, up to 8"
    )
    excluded_count: int = 0
    excluded_reasons: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Excluded targets per reason, the 8 most common reasons; excluded_count covers all"
        ),
    )
    ordering_group_count: int = Field(
        default=0, description="Groups that run one after another; 0 when the order is free"
    )
    directionality: str | None = Field(
        default=None, description="The coupling direction the planner selected, when it says so"
    )
    batch_hint_count: int | None = Field(
        default=None,
        description="Distinct batch hints given to targets; null when the run recorded none",
    )
    sample_batch_hints: list[str] = Field(
        default_factory=list, description="The first distinct batch hints, up to 8"
    )


class SkippedRunsSummary(BaseModel):
    """Task runs of a segment that never started, by why."""

    excluded: int = Field(description="A filter excluded their target, which is no failure")
    after_failure: int = Field(description="A task run they depend on failed")


class BackendChangeSummary(BaseModel):
    """How a hardware-mode barrier sets up or takes over the hardware, from the spec."""

    backend: str | None = Field(default=None, description="The run's backend")
    configuration_mode: str | None = Field(
        default=None, description="The layout a ConfigureAll step selects, such as ge-ef-cr"
    )
    execution_mode: str | None = Field(
        default=None, description="The execution mode of a step that batches the hardware itself"
    )


class WorkflowOverviewStep(StepTaskCounts):
    """One step of the run's calibration spec, with the tasks it recorded so far."""

    index: int = Field(description="1-based position in the calibration spec")
    key: str = Field(
        description=(
            "Identifier of the step in the run, as its execution records it; prefixed with "
            '"call-<n>:" when the run made several session.run() calls'
        )
    )
    step_id: str | None = None
    name: str
    step_type: str
    kind: StepKind
    barrier_mode: BarrierMode = Field(
        description="How the engine runs the step: none within a segment, else its barrier"
    )
    status: str = Field(
        description=(
            "The step's own status, from its tasks as in run_progress: pending before its first "
            "one, and skipped when the run or its segment ended without running any. A filter or "
            "barrier, which runs none, is completed once it was passed"
        )
    )
    call_ids: list[str]
    task_names: list[str]
    continue_on_failure: bool = False
    target_plan: TargetPlanSummaryView | None = Field(
        default=None, description="Null until the step's segment starts, and for unplanned steps"
    )
    condition: StepCondition | None = Field(
        default=None, description="For a filter: what it asks of each qubit, and of which step"
    )
    filter_result: FilterResultSummary | None = Field(
        default=None, description="For a filter: null until its segment ended"
    )


class WorkflowOverviewSegment(BaseModel):
    """Consecutive steps scheduled together, or one barrier step.

    Filters and ``Barrier`` steps belong to the segment of the steps around them. Every earlier
    segment ends before a later one starts.
    """

    segment_id: str = Field(
        description='Prefixed with "call-<n>:" when the run made several session.run() calls'
    )
    call_index: int | None = Field(
        default=None,
        description="1-based session.run() call it belongs to; null when the run made one",
    )
    kind: Literal["calibration", "barrier"]
    barrier_reason: BarrierMode = Field(description="none for a calibration segment")
    boundary: Literal["planning", "policy"] | None = Field(
        default=None,
        description=(
            "Why a calibration segment waits for the one before it: planning when its first "
            "step picks its targets from every earlier result, which is known before the segment "
            "starts only when the step names its scheduler; policy when its scheduling policy "
            "differs"
        ),
    )
    scheduling_policy: str | None = Field(
        default=None,
        description=(
            "Policy that orders the segment's ready work on the scheduler. Null for a barrier, "
            "and for an execution that recorded none"
        ),
    )
    execution_id: str | None = Field(
        default=None, description="The segment's own execution, once it has started"
    )
    status: str = Field(
        description=(
            "The execution's status; pending before the segment starts, and skipped when the "
            "run ended without reaching it"
        )
    )
    steps: list[WorkflowOverviewStep]
    skipped_runs: SkippedRunsSummary | None = Field(
        default=None, description="Null until the segment ended, and for a barrier"
    )
    backend_change: BackendChangeSummary | None = Field(
        default=None, description="For a hardware-mode barrier"
    )


class WorkflowOverviewEdge(BaseModel):
    """Step ``from_key`` comes before step ``to_key``."""

    from_key: str
    to_key: str
    reason: ControlEdgeReason
    is_global_barrier: bool = Field(
        description=(
            "True when every target waits: at a Barrier step, or between segments. False "
            "otherwise, where each target goes on as soon as its own earlier step ended"
        )
    )


class WorkflowRunOverview(BaseModel):
    """The planned workflow of one run, built from the exact spec, or specs, it ran."""

    spec_digest: str | None = Field(
        default=None, description="Digest of the run's spec; null when it ran several"
    )
    segments: list[WorkflowOverviewSegment]
    edges: list[WorkflowOverviewEdge]
