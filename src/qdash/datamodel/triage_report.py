"""The structured report a triage's Agent submits: one finding per flagged target.

Each finding classifies one target (``subject``: a ``qubit`` or a ``coupling``) on two closed
axes: ``cause``, what best explains why the target was flagged, and ``status``, what happened or
comes next. A finding whose status is ``action_proposed`` carries the machine-executable
follow-up (``proposed_action``); a follow-up only a person can do is ``needs_human`` with its
guidance in ``next_step``.

Vocabulary rules. The five vocabularies below are small, closed, task-agnostic, and
append-only, like HTTP status codes:

- Never add a task-specific symptom (``telegraph_noise``, ``chevron_drift``): name it in a
  finding's ``summary`` and ``evidence`` and in the task knowledge.
- Never rename or delete an issued code, or change its meaning. To retire one, remove it from
  the write models (the ``*Input`` models) while readers keep accepting it.

Strict on write, tolerant on read. A submission is validated against the ``*Input`` models,
whose codes are enums and whose text is bounded, and against the invariants in
:func:`validate_triage_report`. What is stored and read back uses :class:`TriageReport`, whose
codes are plain strings without bounds: a stored record with a code this version does not
know, older or newer, still loads, and saving its document never drops it.

:func:`triage_report_contract_payload` exports the vocabularies with their definitions and the
bounds; ``packages/pi-qdash/extensions/tools/triage-report-contract.json`` is generated from it
(``scripts/generate_triage_report_contract.py``), so every agent shares the same values.
"""

from __future__ import annotations

import json
import math
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    Field,
    JsonValue,
    ValidationError,
    field_validator,
    model_validator,
)

TRIAGE_REPORT_SCHEMA_VERSION = 1


class TriageSubjectKind(StrEnum):
    """What a finding is about."""

    QUBIT = "qubit"
    COUPLING = "coupling"


class TriageCause(StrEnum):
    """What best explains why a target was flagged."""

    FALSE_ALARM = "false_alarm"
    DEVICE = "device"
    HARDWARE = "hardware"
    PARAMETER = "parameter"
    ANALYSIS = "analysis"
    SOFTWARE = "software"
    INCONCLUSIVE = "inconclusive"


class TriageFindingStatus(StrEnum):
    """What happened to a finding during the triage, or what comes next."""

    NO_ACTION_NEEDED = "no_action_needed"
    RESOLVED_BY_REANALYSIS = "resolved_by_reanalysis"
    RESOLVED_BY_RETRY = "resolved_by_retry"
    ACTION_PROPOSED = "action_proposed"
    NEEDS_HUMAN = "needs_human"


class TriageConfidence(StrEnum):
    """How strongly the evidence supports a finding."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class TriageActionKind(StrEnum):
    """A machine-executable follow-up a finding proposes."""

    RUN_TASK = "run_task"
    REANALYZE_RESULT = "reanalyze_result"


SUBJECT_KIND_DEFINITIONS: dict[TriageSubjectKind, str] = {
    TriageSubjectKind.QUBIT: 'A single qubit, identified by its qid, such as "46".',
    TriageSubjectKind.COUPLING: 'A qubit pair, identified by its coupling ID, such as "0-1".',
}

CAUSE_DEFINITIONS: dict[TriageCause, str] = {
    TriageCause.FALSE_ALARM: (
        "The gate flagged a borderline metric, but the measurement and its fit are valid; "
        "never for a target that failed and recovered on a retry."
    ),
    TriageCause.DEVICE: (
        "An intrinsic limitation of the qubit or coupling itself, such as an uncoupled qubit "
        "or a genuinely short T1 with a clean fit; needs positive evidence for it, and when "
        "the cause cannot be separated from the wiring or readout chain, use hardware or "
        "inconclusive instead."
    ),
    TriageCause.HARDWARE: (
        "A fault in the shared control, readout, or measurement path: wiring, attenuation, a "
        "cryostat line, crosstalk, or multiplexing, including a whole-MUX loss."
    ),
    TriageCause.PARAMETER: (
        "Recoverable by changing measurement parameters, such as the frequency range, power, "
        "amplitude, shots, or interval."
    ),
    TriageCause.ANALYSIS: (
        "The raw data shows a real feature that the automated analysis or fit missed or "
        "misfit, even when the task has no offline reanalysis tool."
    ),
    TriageCause.SOFTWARE: (
        "A software or framework exception, or an analysis code or contract defect, such as "
        "a traceback or a NaN crash."
    ),
    TriageCause.INCONCLUSIVE: (
        "The available evidence cannot separate the causes safely, for example without "
        "figures or task knowledge, or with conflicting history."
    ),
}

STATUS_DEFINITIONS: dict[TriageFindingStatus, str] = {
    TriageFindingStatus.NO_ACTION_NEEDED: (
        "Nothing further to do: a false_alarm, or a confirmed device cause with nothing to run."
    ),
    TriageFindingStatus.RESOLVED_BY_REANALYSIS: (
        "Offline reanalysis during this triage fixed and verified the result."
    ),
    TriageFindingStatus.RESOLVED_BY_RETRY: (
        "A bounded hardware retry during this triage recovered the target; only in "
        "auto_recover with a recovery session."
    ),
    TriageFindingStatus.ACTION_PROPOSED: (
        "A concrete, machine-executable follow-up is ready for approval; requires proposed_action."
    ),
    TriageFindingStatus.NEEDS_HUMAN: (
        "A person must investigate or act, such as a wiring check or a code fix; put the "
        "guidance in next_step, with no proposed_action."
    ),
}

CONFIDENCE_DEFINITIONS: dict[TriageConfidence, str] = {
    TriageConfidence.HIGH: "The evidence is direct and rules out the other causes.",
    TriageConfidence.MEDIUM: (
        "The evidence supports the cause but does not rule out every alternative."
    ),
    TriageConfidence.LOW: "The evidence is thin or missing; list what is missing in evidence_gaps.",
}

ACTION_KIND_DEFINITIONS: dict[TriageActionKind, str] = {
    TriageActionKind.RUN_TASK: (
        "Run task_name on the finding's subject with parameters, as a retry or a verification run."
    ),
    TriageActionKind.REANALYZE_RESULT: (
        "Reanalyze a stored task result (task_id, else the finding's primary_task_id) offline "
        "with parameters, without hardware."
    ),
}

# Bounds of a submitted report, enforced alike by the submit tool, the agent runtime, and
# validate_triage_report. The byte bound counts the report as compact JSON in UTF-8.
MAX_TRIAGE_FINDINGS = 256
MAX_TRIAGE_SUBJECT_ID_CHARS = 64
MAX_TRIAGE_TASK_ID_CHARS = 128
MAX_TRIAGE_TASK_NAME_CHARS = 128
MAX_TRIAGE_EVIDENCE_TASK_IDS = 20
MAX_TRIAGE_EVIDENCE_GAPS = 10
MAX_TRIAGE_EVIDENCE_GAP_CHARS = 300
MAX_TRIAGE_FINDING_SUMMARY_CHARS = 400
MAX_TRIAGE_FINDING_EVIDENCE_CHARS = 800
MAX_TRIAGE_FINDING_NEXT_STEP_CHARS = 400
MAX_TRIAGE_ACTION_RATIONALE_CHARS = 500
MAX_TRIAGE_OVERALL_SUMMARY_CHARS = 1_000
MAX_TRIAGE_REPORT_BYTES = 200_000

_TaskId = Annotated[str, Field(min_length=1, max_length=MAX_TRIAGE_TASK_ID_CHARS)]
_EvidenceGap = Annotated[str, Field(max_length=MAX_TRIAGE_EVIDENCE_GAP_CHARS)]


# The integers a submission carries exactly: JavaScript's safe integers, which survive
# JSON.stringify, json.loads, and a MongoDB int64 unchanged. Past them a double has gaps, and the
# decimal the tool writes may parse here as a different integer. An integral value is judged by
# its value, float or int alike, as the submit tool judges it.
MIN_TRIAGE_PARAMETER_INT = -(2**53 - 1)
MAX_TRIAGE_PARAMETER_INT = 2**53 - 1


def unstorable_number(value: Any) -> str | None:
    """Why a number in ``proposed_action.parameters`` cannot be kept, or None when it can.

    Non-finite numbers and integral values outside JavaScript's safe integers
    (``±(2**53 - 1)``) are refused, at any depth.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return f"{value} is not a finite number"
        if value.is_integer() and not (
            MIN_TRIAGE_PARAMETER_INT <= value <= MAX_TRIAGE_PARAMETER_INT
        ):
            return f"{value:g} is an integer outside the safe integers ±(2**53 - 1)"
        return None
    if isinstance(value, int) and not (
        MIN_TRIAGE_PARAMETER_INT <= value <= MAX_TRIAGE_PARAMETER_INT
    ):
        return f"{value} is an integer outside the safe integers ±(2**53 - 1)"
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    for item in items:
        reason = unstorable_number(item)
        if reason is not None:
            return reason
    return None


def _present(value: str | None) -> bool:
    return value is not None and value.strip() != ""


# -- Write models: what a submission must satisfy ----------------------------------------------


class TriageSubjectInput(BaseModel):
    """The target of a submitted finding."""

    kind: TriageSubjectKind
    id: str = Field(min_length=1, max_length=MAX_TRIAGE_SUBJECT_ID_CHARS)


class TriageProposedActionInput(BaseModel):
    """A submitted machine-executable follow-up; nothing runs it on its own."""

    kind: TriageActionKind
    task_name: str | None = Field(default=None, max_length=MAX_TRIAGE_TASK_NAME_CHARS)
    task_id: str | None = Field(default=None, max_length=MAX_TRIAGE_TASK_ID_CHARS)
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    rationale: str = Field(max_length=MAX_TRIAGE_ACTION_RATIONALE_CHARS)

    @field_validator("parameters")
    @classmethod
    def _storable_numbers(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        reason = unstorable_number(value)
        if reason is not None:
            msg = f"parameters cannot be stored: {reason}"
            raise ValueError(msg)
        return value


class TriageFindingInput(BaseModel):
    """A submitted finding about one flagged target."""

    subject: TriageSubjectInput
    cause: TriageCause
    status: TriageFindingStatus
    confidence: TriageConfidence
    primary_task_id: str | None = Field(default=None, max_length=MAX_TRIAGE_TASK_ID_CHARS)
    evidence_task_ids: list[_TaskId] = Field(
        default_factory=list, max_length=MAX_TRIAGE_EVIDENCE_TASK_IDS
    )
    summary: str = Field(max_length=MAX_TRIAGE_FINDING_SUMMARY_CHARS)
    evidence: str = Field(max_length=MAX_TRIAGE_FINDING_EVIDENCE_CHARS)
    next_step: str = Field(max_length=MAX_TRIAGE_FINDING_NEXT_STEP_CHARS)
    evidence_gaps: list[_EvidenceGap] = Field(
        default_factory=list, max_length=MAX_TRIAGE_EVIDENCE_GAPS
    )
    proposed_action: TriageProposedActionInput | None = None

    @model_validator(mode="after")
    def _action_matches_status(self) -> Self:
        proposed = self.status == TriageFindingStatus.ACTION_PROPOSED
        action = self.proposed_action
        if proposed and action is None:
            msg = "status action_proposed requires a proposed_action"
            raise ValueError(msg)
        if not proposed and action is not None:
            msg = f"status {self.status.value} takes no proposed_action; use action_proposed"
            raise ValueError(msg)
        if action is None:
            return self
        if action.kind == TriageActionKind.RUN_TASK and not _present(action.task_name):
            msg = "proposed_action run_task requires a task_name"
            raise ValueError(msg)
        if (
            action.kind == TriageActionKind.REANALYZE_RESULT
            and not _present(action.task_id)
            and not _present(self.primary_task_id)
        ):
            msg = "proposed_action reanalyze_result requires a task_id or the primary_task_id"
            raise ValueError(msg)
        return self


class TriageReportInput(BaseModel):
    """A submitted report: one finding per flagged target, each target once."""

    schema_version: Literal[1]
    findings: list[TriageFindingInput] = Field(min_length=1, max_length=MAX_TRIAGE_FINDINGS)
    overall_summary: str | None = Field(default=None, max_length=MAX_TRIAGE_OVERALL_SUMMARY_CHARS)

    @model_validator(mode="after")
    def _each_subject_once(self) -> Self:
        seen: set[tuple[str, str]] = set()
        for finding in self.findings:
            key = (finding.subject.kind.value, finding.subject.id)
            if key in seen:
                msg = f"subject {key[0]} {key[1]} has more than one finding"
                raise ValueError(msg)
            seen.add(key)
        return self


# -- Read models: what is stored and returned ---------------------------------------------------


class TriageSubject(BaseModel):
    """The target of a stored finding; ``kind`` is any code, known or not."""

    kind: str
    id: str


class TriageProposedAction(BaseModel):
    """A stored follow-up; ``kind`` is any code, known or not."""

    kind: str
    task_name: str | None = None
    task_id: str | None = None
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    rationale: str


class TriageFinding(BaseModel):
    """A stored finding; its codes are any strings, so unknown ones still load."""

    subject: TriageSubject
    cause: str
    status: str
    confidence: str
    primary_task_id: str | None = None
    evidence_task_ids: list[str] = Field(default_factory=list)
    summary: str
    evidence: str
    next_step: str
    evidence_gaps: list[str] = Field(default_factory=list)
    proposed_action: TriageProposedAction | None = None


class TriageReport(BaseModel):
    """The structured report a triage kept: its findings and an optional overall summary."""

    schema_version: int = TRIAGE_REPORT_SCHEMA_VERSION
    findings: list[TriageFinding] = Field(default_factory=list)
    overall_summary: str | None = None


class TriageReportRejectedError(ValueError):
    """A submitted report breaks the contract; the message says how."""


def triage_report_bytes(value: Any) -> int:
    """``value`` as compact JSON, in UTF-8 bytes: the size every bound of a report counts."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def submitted_triage_report(report: TriageReport) -> dict[str, Any]:
    """``report`` as it was submitted: only the fields the submission set, as JSON.

    The canonical form a report travels in once accepted, so checking it again measures what
    the Agent sent, never the defaults the read model fills in. ``report`` must have been built
    from such a form (as ``accepted_triage_report`` builds it).
    """
    return report.model_dump(mode="json", exclude_unset=True)


def validate_triage_report(value: Any, *, read_only: bool) -> TriageReportInput:
    """The submitted report, checked against every write rule; raises when it breaks one.

    ``read_only`` (a triage that runs no retry) refuses ``resolved_by_retry``.
    """
    try:
        size = triage_report_bytes(value)
    except (TypeError, ValueError) as err:
        msg = f"the report is not JSON: {err}"
        raise TriageReportRejectedError(msg) from err
    if size > MAX_TRIAGE_REPORT_BYTES:
        msg = f"the report is {size} bytes as compact JSON; at most {MAX_TRIAGE_REPORT_BYTES}"
        raise TriageReportRejectedError(msg)
    try:
        report = TriageReportInput.model_validate(value)
    except ValidationError as err:
        raise TriageReportRejectedError(str(err)) from err
    if read_only:
        for finding in report.findings:
            if finding.status == TriageFindingStatus.RESOLVED_BY_RETRY:
                msg = (
                    f"subject {finding.subject.kind.value} {finding.subject.id} is "
                    "resolved_by_retry, but this triage runs no retry"
                )
                raise TriageReportRejectedError(msg)
    return report


def _entries(definitions: dict[Any, str], enum: type[StrEnum]) -> list[dict[str, str]]:
    return [{"value": member.value, "definition": definitions[member]} for member in enum]


def triage_report_contract_payload() -> dict[str, Any]:
    """The submission contract shared with pi-qdash: vocabularies, definitions, and bounds."""
    return {
        "$comment": (
            "Generated from src/qdash/datamodel/triage_report.py by "
            "scripts/generate_triage_report_contract.py; do not edit."
        ),
        "schema_version": TRIAGE_REPORT_SCHEMA_VERSION,
        "limits": {
            "maxFindings": MAX_TRIAGE_FINDINGS,
            "maxSubjectIdChars": MAX_TRIAGE_SUBJECT_ID_CHARS,
            "maxTaskIdChars": MAX_TRIAGE_TASK_ID_CHARS,
            "maxTaskNameChars": MAX_TRIAGE_TASK_NAME_CHARS,
            "maxEvidenceTaskIds": MAX_TRIAGE_EVIDENCE_TASK_IDS,
            "maxEvidenceGaps": MAX_TRIAGE_EVIDENCE_GAPS,
            "maxEvidenceGapChars": MAX_TRIAGE_EVIDENCE_GAP_CHARS,
            "maxSummaryChars": MAX_TRIAGE_FINDING_SUMMARY_CHARS,
            "maxEvidenceChars": MAX_TRIAGE_FINDING_EVIDENCE_CHARS,
            "maxNextStepChars": MAX_TRIAGE_FINDING_NEXT_STEP_CHARS,
            "maxRationaleChars": MAX_TRIAGE_ACTION_RATIONALE_CHARS,
            "maxOverallSummaryChars": MAX_TRIAGE_OVERALL_SUMMARY_CHARS,
            "maxReportBytes": MAX_TRIAGE_REPORT_BYTES,
        },
        "subject_kinds": _entries(SUBJECT_KIND_DEFINITIONS, TriageSubjectKind),
        "causes": _entries(CAUSE_DEFINITIONS, TriageCause),
        "statuses": _entries(STATUS_DEFINITIONS, TriageFindingStatus),
        "confidences": _entries(CONFIDENCE_DEFINITIONS, TriageConfidence),
        "action_kinds": _entries(ACTION_KIND_DEFINITIONS, TriageActionKind),
    }


__all__ = [
    "ACTION_KIND_DEFINITIONS",
    "CAUSE_DEFINITIONS",
    "CONFIDENCE_DEFINITIONS",
    "MAX_TRIAGE_REPORT_BYTES",
    "STATUS_DEFINITIONS",
    "SUBJECT_KIND_DEFINITIONS",
    "TRIAGE_REPORT_SCHEMA_VERSION",
    "TriageActionKind",
    "TriageCause",
    "TriageConfidence",
    "TriageFinding",
    "TriageFindingInput",
    "TriageFindingStatus",
    "TriageProposedAction",
    "TriageProposedActionInput",
    "TriageReport",
    "TriageReportInput",
    "TriageReportRejectedError",
    "TriageSubject",
    "TriageSubjectInput",
    "TriageSubjectKind",
    "submitted_triage_report",
    "triage_report_bytes",
    "triage_report_contract_payload",
    "unstorable_number",
    "validate_triage_report",
]
