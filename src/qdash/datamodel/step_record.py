"""What a step of a run records in its own Execution's note.

Every step a run reaches is one Execution. Its note names the step with these keys, next to
the run identity and plan the run writes on every step:

- ``step_index``: 1-based position in the run's plan.
- ``step_key``: the step occurrence's identifier in the plan (see :func:`step_keys`).
- ``step_kind``: ``"calibration"`` for a step that measures, ``"transform"`` for one that only
  plans (``GenerateCRSchedule``), ``"filter"`` for filters that ran with no calibration step.
- ``step_type``: the step's class name.
- ``step_id``: a calibration step's plan-scoped ``step_id`` (filters reference it); transforms
  and filters have none.
- ``scheduling_policy``: the policy that ordered a scheduled step, and its whole Execution.

One flow may run several specs, each a call of its own:

- ``workflow_call_id``: the same on every Execution of one call, different for each call.
- ``workflow_spec``: the normalized spec the call ran, on its first Execution only.

A transform step also records its outcome under ``transform_result``
(:class:`TransformStepRecord`). Executions recorded before transforms had their own
Execution carry none of the ``step_kind``, ``step_key`` or ``transform_result`` keys; nothing
is inferred for them.

Filters run with the steps around them, so they share those steps' Execution. Its
``filter_results`` maps each filter's step key to what it decided (:class:`FilterRecord`),
written once the steps and filters of the Execution ended.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "NOTE_FILTER_RESULTS",
    "NOTE_SCHEDULING_POLICY",
    "NOTE_STEP_KEY",
    "NOTE_STEP_KIND",
    "NOTE_STEP_TYPE",
    "NOTE_TRANSFORM_RESULT",
    "NOTE_WORKFLOW_CALL_ID",
    "NOTE_WORKFLOW_SPEC",
    "PLAN_RECORDS_TRANSFORMS",
    "ExcludedTarget",
    "FilterRecord",
    "TransformStepRecord",
    "read_filter_records",
    "read_transform_record",
    "step_keys",
]

NOTE_STEP_KEY = "step_key"
NOTE_STEP_KIND = "step_kind"
NOTE_STEP_TYPE = "step_type"
NOTE_SCHEDULING_POLICY = "scheduling_policy"
NOTE_TRANSFORM_RESULT = "transform_result"
NOTE_FILTER_RESULTS = "filter_results"
NOTE_WORKFLOW_CALL_ID = "workflow_call_id"
NOTE_WORKFLOW_SPEC = "workflow_spec"
PLAN_RECORDS_TRANSFORMS = "records_transform_steps"
"""Key of ``note.pipeline`` set by workers that record every transform in an Execution.

A plan without it comes from a run recorded before then: its transforms have no
Execution, and a reader must not report them as pending or failed.
"""

TransformKind = Literal["filter", "cr_schedule", "transform"]


class ExcludedTarget(BaseModel):
    """A candidate a filter left out, and why."""

    model_config = ConfigDict(extra="ignore")

    target: str = Field(description="Qubit ID the filter removed from the candidates")
    reason: str = Field(description="Why it did not pass, read from the source result")


class FilterRecord(BaseModel):
    """What one filter of a run decided, qubit by qubit.

    ``input_qids`` are the candidates earlier filters left; each is eligible, excluded with a
    reason, or pending (the run ended before its result was known, so it is no candidate).
    """

    model_config = ConfigDict(extra="ignore")

    condition: Literal["status", "metric"] = Field(description="What the filter compares")
    source_step: str = Field(description="Key of the step whose results it reads")
    source_call_id: str | None = Field(
        default=None, description="Call it reads; null for every call of the step"
    )
    metric: str | None = Field(default=None, description="FilterByMetric: the metric compared")
    threshold: float | None = Field(default=None, description="FilterByMetric: minimum kept")
    input_qids: list[str] = Field(default_factory=list, description="Candidates it decided on")
    eligible_qids: list[str] = Field(default_factory=list, description="Candidates it kept")
    excluded: list[ExcludedTarget] = Field(
        default_factory=list, description="Each candidate it removed, with the reason"
    )
    pending_qids: list[str] = Field(
        default_factory=list, description="Candidates it never decided on"
    )

    @computed_field
    @property
    def counts(self) -> dict[str, int]:
        """How many candidates went in and how each of them ended."""
        return {
            "input": len(self.input_qids),
            "eligible": len(self.eligible_qids),
            "excluded": len(self.excluded),
            "pending": len(self.pending_qids),
        }


class TransformStepRecord(BaseModel):
    """The outcome of one transform step, copied when the step ended.

    Lists are snapshots: later steps never change a recorded outcome. Fields that do not
    apply to a kind stay at their defaults (``None`` or empty).
    """

    model_config = ConfigDict(extra="ignore")

    kind: TransformKind = Field(
        description='"filter", "cr_schedule", or "transform" for a custom transform step'
    )
    input_qids: list[str] = Field(default_factory=list, description="Candidates before the step")
    output_qids: list[str] = Field(default_factory=list, description="Candidates after the step")
    input_couplings: list[str] = Field(
        default_factory=list, description="Candidate couplings before the step"
    )
    output_couplings: list[str] = Field(
        default_factory=list, description="Candidate couplings after the step"
    )
    excluded: list[ExcludedTarget] = Field(
        default_factory=list, description="Filters: each removed candidate with its reason"
    )
    criteria: str | None = Field(default=None, description="Filters: the condition applied")
    source_step: str | None = Field(
        default=None, description="Filters: step_id read; null for the latest one-qubit result"
    )
    source_call_id: str | None = Field(default=None, description="Filters: call_id read")
    metric: str | None = Field(default=None, description="FilterByMetric: the metric compared")
    threshold: float | None = Field(default=None, description="FilterByMetric: minimum kept")
    source_found: bool | None = Field(
        default=None,
        description=(
            "Filters: false when no one-qubit result existed, so every candidate was kept "
            "unfiltered"
        ),
    )
    groups: list[list[str]] | None = Field(
        default=None,
        description="cr_schedule: parallel groups of control-target couplings, in order",
    )
    max_parallel_ops: int | None = Field(default=None, description="cr_schedule: group cap")
    direction: str | None = Field(
        default=None, description='cr_schedule: "forward", "reverse" or "as listed"'
    )
    message: str | None = Field(
        default=None, description="Why the step produced nothing, when it did not"
    )


def read_transform_record(note: dict[str, Any] | None) -> TransformStepRecord | None:
    """The transform outcome in an Execution note, or None when absent or unreadable."""
    raw = (note or {}).get(NOTE_TRANSFORM_RESULT)
    if not isinstance(raw, dict):
        return None
    try:
        return TransformStepRecord.model_validate(raw)
    except ValidationError:
        return None


def read_filter_records(note: dict[str, Any] | None) -> dict[str, FilterRecord]:
    """What each filter recorded in an Execution note decided, by step key.

    Empty until the Execution's steps ended; an unreadable entry is left out.
    """
    raw = (note or {}).get(NOTE_FILTER_RESULTS)
    records: dict[str, FilterRecord] = {}
    for key, entry in raw.items() if isinstance(raw, dict) else ():
        try:
            records[str(key)] = FilterRecord.model_validate(entry)
        except ValidationError:
            continue
    return records


def step_keys(steps: Sequence[tuple[str, str | None]]) -> list[str]:
    """The identifier of each step occurrence of one plan, in plan order.

    ``steps`` lists each step's ``(name, step_id)``; transforms have no ``step_id``. A
    calibration step is identified by its ``step_id``, which a plan keeps unique. A transform
    is identified by its name when no other step uses it, else by ``<name>_<index>`` with its
    1-based position, so repeated filters stay apart. The keys depend on the plan alone.
    """
    reserved = {step_id for _, step_id in steps if step_id is not None and step_id != ""}
    repeats = Counter(name for name, step_id in steps if step_id is None or step_id == "")
    used = set(reserved)
    keys: list[str] = []
    for index, (name, step_id) in enumerate(steps, start=1):
        if step_id is not None and step_id != "":
            keys.append(step_id)
            continue
        key = name if repeats[name] == 1 and name not in reserved else f"{name}_{index}"
        while key in used:
            key = f"{key}_{index}"
        used.add(key)
        keys.append(key)
    return keys
