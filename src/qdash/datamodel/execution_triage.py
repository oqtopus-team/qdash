"""Read-only Agent diagnosis of one execution's failed and warned task results.

An operator starts it by hand from the execution page, for the whole execution or for one
qubit or task result. The deterministic gate of the post-run triage (``run_triage_gate``)
decides what needs attention; only an execution the gate flags opens an Agent chat, and that
chat is read-only (``triage_only``), so a diagnosis never measures. Unlike a run's triage it
needs no calibration run: any execution that ended can be diagnosed, standalone or not.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic field type

from pydantic import BaseModel, Field, JsonValue

from qdash.datamodel.run_triage import RunTriageMode, RunTriageStatus
from qdash.datamodel.triage_report import TriageReport  # noqa: TC001 - Pydantic field

# A diagnosis in one of these states holds its scope: another of the same scope is refused.
ACTIVE_EXECUTION_TRIAGE_STATUSES = frozenset(
    {RunTriageStatus.PENDING, RunTriageStatus.EVALUATING_GATE, RunTriageStatus.RUNNING}
)


def execution_triage_scope_key(execution_id: str, qid: str | None, task_id: str | None) -> str:
    """The key one active diagnosis of an execution, qubit, and task result holds."""
    return f"{execution_id}|qid={qid or '*'}|task={task_id or '*'}"


class ExecutionTriageEvidenceTask(BaseModel):
    """One task result of the execution a diagnosis cites or flagged, with its figures."""

    task_id: str
    task_name: str
    qid: str
    status: str
    figure_path: list[str] = Field(default_factory=list)


class ExecutionTriageUsage(BaseModel):
    """The tokens and cost of the diagnosis's Agent turn, summed over its model requests."""

    input_tokens: int
    output_tokens: int
    total_tokens: int
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = Field(
        default=None, description="Cost in US dollars, when the provider reported one"
    )


class ExecutionTriageEvaluationSummary(BaseModel):
    """What one ``qcal_evaluate`` call of a diagnosis judged, read from its evaluation record."""

    model: str | None = Field(default=None, description="The judging model (provider/name)")
    fallback: bool | None = Field(
        default=None, description="True when the conversation's model judged instead"
    )
    task_id: str | None = Field(default=None, description="The task result the figures came from")
    task_name: str | None = None
    status: str | None = Field(
        default=None, description="The calibration_diagnosis status code, such as SUCCESS"
    )
    outcome: str | None = Field(
        default=None,
        description="The experimental_conclusion outcome (expected, suboptimal, anomalous, ...)",
    )
    fit_reliability: str | None = Field(
        default=None, description="The fit_reliability assessment (reliable, unreliable, no_fit)"
    )
    success: bool | None = Field(default=None, description="The status is SUCCESS")


class ExecutionTriageToolStep(BaseModel):
    """One tool call of a diagnosis's Agent turn, in the order the calls started."""

    tool: str
    label: str = ""
    args: dict[str, JsonValue] | None = Field(
        default=None,
        description="The call's arguments, with secrets redacted and long values truncated",
    )
    is_error: bool = False
    duration_ms: int | None = Field(
        default=None, description="Milliseconds from the call's start to its end, when it ended"
    )
    figures: list[str] = Field(default_factory=list, description="Figure paths the call fetched")
    evaluation: ExecutionTriageEvaluationSummary | None = Field(
        default=None, description="What a qcal_evaluate call judged"
    )


class ExecutionTriageListItemModel(BaseModel):
    """One diagnosis of an execution as lists show it: everything but its structured report."""

    evaluation_id: str = Field(description="Diagnosis identifier (etr_<hex>)")
    project_id: str
    execution_id: str
    execution_name: str = ""
    chip_id: str
    qid: str | None = Field(default=None, description="Only this qubit or coupling, when set")
    task_id: str | None = Field(default=None, description="Only this task result, when set")
    mode: RunTriageMode = Field(
        default=RunTriageMode.TRIAGE_ONLY,
        description="Always triage_only: a diagnosis reads and never measures",
    )
    status: RunTriageStatus = RunTriageStatus.PENDING
    flagged_count: int = Field(default=0, description="Task results the gate flagged")
    flagged_qids: list[str] = Field(default_factory=list)
    flagged_task_ids: list[str] = Field(default_factory=list)
    summary: str | None = Field(
        default=None,
        description="The Agent's report: the Triage Summary table and its Detailed Findings",
    )
    evidence_tasks: list[ExecutionTriageEvidenceTask] = Field(
        default_factory=list,
        description=(
            "Task results the structured report's findings cite, then those the summary cites, "
            "then the flagged ones, with their figures"
        ),
    )
    chat_session_id: str | None = Field(
        default=None, description="The Agent chat session of triggered_by the diagnosis ran in"
    )
    triggered_by: str = Field(description="The user the diagnosis runs as")
    model: str | None = Field(
        default=None,
        description="Agent model used for this diagnosis (provider/name); unset when none ran",
    )
    thinking: str | None = Field(
        default=None, description="Thinking level requested for this diagnosis, when one was set"
    )
    evaluation_model: str | None = Field(
        default=None, description="Evaluation model used for qcal_evaluate calls (provider/name)"
    )
    include_provenance: bool | None = Field(
        default=None,
        description=(
            "Whether the Agent read the chip-scoped parameter history and lineage; unset when "
            "no Agent turn ran"
        ),
    )
    duration_ms: int | None = Field(
        default=None, description="How long the Agent turn ran, in milliseconds"
    )
    usage: ExecutionTriageUsage | None = Field(
        default=None,
        description="Tokens and cost of the Agent turn, when its provider reported them",
    )
    tool_call_count: int | None = Field(
        default=None, description="Tool calls the Agent turn made, when its trace was recorded"
    )
    has_evidence_bundle: bool = Field(
        default=False,
        description=(
            "A triage context or tool trace was recorded; read it from the diagnosis bundle"
        ),
    )
    error: str | None = None
    requested_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ExecutionTriageModel(ExecutionTriageListItemModel):
    """One diagnosis of an execution, as stored and as the API returns it."""

    report: TriageReport | None = Field(
        default=None,
        description=(
            "The structured report the Agent submitted with qdash_submit_triage_report: one "
            "finding per flagged qubit or coupling. Unset when it submitted none; the summary "
            "then holds the whole report"
        ),
    )


__all__ = [
    "ACTIVE_EXECUTION_TRIAGE_STATUSES",
    "ExecutionTriageEvaluationSummary",
    "ExecutionTriageEvidenceTask",
    "ExecutionTriageListItemModel",
    "ExecutionTriageModel",
    "ExecutionTriageToolStep",
    "ExecutionTriageUsage",
    "execution_triage_scope_key",
]
