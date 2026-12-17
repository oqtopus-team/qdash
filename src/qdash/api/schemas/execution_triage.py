"""Schema definitions for read-only Agent diagnoses of executions."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from qdash.agent.contracts import ChatThinkingLevel
from qdash.datamodel.execution_triage import (
    ExecutionTriageListItemModel,
    ExecutionTriageModel,
    ExecutionTriageToolStep,
)
from qdash.datamodel.run_triage import RunTriageStatus


class ChatModelSelection(BaseModel):
    """A configured model selected for a diagnosis, by provider and name.

    It names one of ``chat_models`` as ``chat_model`` and one of ``evaluation_models`` as
    ``evaluation_model``.
    """

    provider: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)


class TriageExecutionRequest(BaseModel):
    """What part of an execution to diagnose; both unset diagnoses the whole execution."""

    qid: str | None = Field(
        default=None, min_length=1, description="Only this qubit or coupling of the execution"
    )
    task_id: str | None = Field(
        default=None, min_length=1, description="Only this task result of the execution"
    )
    chat_model: ChatModelSelection | None = Field(
        default=None,
        description=(
            "Configured chat model to diagnose with; defaults to the first chat model whose "
            "credential the agent runtime has (chat_models[0] when unknown)"
        ),
    )
    thinking: ChatThinkingLevel | None = Field(
        default=None,
        description="How much the Agent thinks; unset keeps the model's configured effort",
    )
    evaluation_model: ChatModelSelection | None = Field(
        default=None,
        description=(
            "Configured evaluation model (one of evaluation_models) the Agent passes to its "
            "qcal_evaluate calls; defaults to the first configured evaluation model whose "
            "credential the agent runtime has (evaluation_models[0] when unknown). Unset with "
            "none available, qcal_evaluate falls back to its own default model"
        ),
    )
    include_provenance: bool = Field(
        default=True,
        description=(
            "Let the Agent read the chip-scoped parameter history and lineage of the flagged "
            "qubits; false diagnoses from the execution alone, to compare the two"
        ),
    )


class ExecutionTriageResponse(ExecutionTriageModel):
    """One read-only Agent diagnosis of an execution."""


class ExecutionTriageListItemResponse(ExecutionTriageListItemModel):
    """One diagnosis as a list of diagnoses shows it, without its structured report."""


class ExecutionDiagnosisBundleResponse(ExecutionTriageModel):
    """One diagnosis with the evidence its Agent turn worked from, for post-analysis.

    Self-contained: the diagnosis's settings (model, evaluation model, thinking, provenance),
    its duration, usage, flags, report, and cited tasks, plus the triage context the Agent
    was given and the ordered trace of its tool calls.
    """

    bundle_version: Literal[1] = Field(default=1, description="Version of this bundle's shape")
    triage_context: dict[str, Any] | None = Field(
        default=None,
        description=(
            "What qdash_build_execution_triage_context returned to the Agent: the Execution "
            "Tree, provenance, cooldown wiring, and figure handles of the flagged qubits. Unset "
            "when the tool did not run, failed, or its context exceeded the stored size bound"
        ),
    )
    tool_trace: list[ExecutionTriageToolStep] = Field(
        default_factory=list,
        description="The Agent turn's tool calls in the order they started",
    )


class ExecutionTriagesResponse(BaseModel):
    """The diagnoses of one execution, newest first."""

    execution_id: str
    latest: ExecutionTriageResponse | None = Field(
        default=None, description="The newest diagnosis of the whole execution, if any"
    )
    evaluations: list[ExecutionTriageResponse] = Field(
        default_factory=list, description="Recent diagnoses of every scope, newest first"
    )


class ListExecutionTriagesResponse(BaseModel):
    """One page of execution diagnoses of the project, newest first."""

    evaluations: list[ExecutionTriageListItemResponse] = Field(
        ...,
        description=(
            "The diagnoses of this page, without their structured reports; read one diagnosis "
            "or its bundle for its report"
        ),
    )
    skip: int = Field(..., description="Newer diagnoses skipped before this page")
    limit: int = Field(..., description="Most diagnoses this page could hold")
    has_more: bool = Field(..., description="Older diagnoses follow this page")
    total: int = Field(..., description="Diagnoses matching the filters across every page")


class ExecutionTriageListParams(BaseModel):
    """Query parameters of the project's diagnosis list."""

    chip_id: str | None = Field(default=None, description="Only diagnoses on this chip")
    execution_id: str | None = Field(default=None, description="Only diagnoses of this execution")
    status: RunTriageStatus | None = Field(default=None, description="Only diagnoses in this state")
    limit: int = Field(default=20, ge=1, le=200, description="Diagnoses to return")
    skip: int = Field(default=0, ge=0, description="Newer diagnoses to skip first")
