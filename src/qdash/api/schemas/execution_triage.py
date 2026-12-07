"""Schema definitions for read-only Agent diagnoses of executions."""

from pydantic import BaseModel, Field

from qdash.datamodel.execution_triage import ExecutionTriageModel


class TriageExecutionRequest(BaseModel):
    """What part of an execution to diagnose; both unset diagnoses the whole execution."""

    qid: str | None = Field(
        default=None, min_length=1, description="Only this qubit or coupling of the execution"
    )
    task_id: str | None = Field(
        default=None, min_length=1, description="Only this task result of the execution"
    )


class ExecutionTriageResponse(ExecutionTriageModel):
    """One read-only Agent diagnosis of an execution."""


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

    evaluations: list[ExecutionTriageResponse]
    skip: int = Field(..., description="Newer diagnoses skipped before this page")
    limit: int = Field(..., description="Most diagnoses this page could hold")
    has_more: bool = Field(..., description="Older diagnoses follow this page")
    total: int = Field(..., description="Diagnoses matching the filters across every page")
