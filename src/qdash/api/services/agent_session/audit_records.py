"""The records one agent session's audit reads, and the facts it derives from them.

``SessionAuditRecords`` loads every record of a session once with batched queries. The fact
builders turn one action's measurement or one evaluation into the plain JSON facts a timeline
event carries and a decision freezes in its evidence snapshot.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Required, TypedDict, cast

from qdash.api.services.agent_execution_links import resolve_chip_links, utc
from qdash.api.services.agent_session.service import AgentSessionService
from qdash.api.services.agent_session_gate import given
from qdash.api.services.audit_timeline import MAX_PARAMETERS, bounded_text, scalar
from qdash.api.services.audit_timeline import scalar_parameters as parameters
from qdash.api.services.audit_timeline import utc as audit_utc
from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentCandidateCommitDocument,
    AgentCandidateSetCommitDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
)
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.dbmodel.agent_session import AgentSessionDocument

JsonScalar = bool | int | float | str | None
"""A finite JSON scalar, as ``audit_timeline.scalar`` keeps it."""


class GateRowFacts(TypedDict):
    """One output of a task result as the session's quality gate judged it."""

    parameter_name: str
    value: float
    error: float
    unit: str
    accepted: bool
    acceptance_basis: str | None
    rejection: str | None
    reason: str
    minimum: float | None
    maximum: float | None


class ArtifactCounts(TypedDict):
    """Where a task result's page is, and how many files of each kind it holds."""

    task_result_path: str
    figures: int
    interactive_figures: int
    raw_data_files: int


class MeasurementFacts(TypedDict, total=False):
    """What QDash's records say about one action's measurement.

    The dispatch keys are always present; execution times appear once an execution is found,
    and the task result keys once a matching task result is.
    """

    dispatch_status: Required[str]
    execution_status: Required[str]
    execution_id: Required[str | None]
    operation_id: Required[str | None]
    requested_overrides: Required[dict[str, float]]
    dispatch_error_recorded: bool
    source_execution_id: Any
    started_at: datetime | None
    finished_at: datetime | None
    task_id: str
    task_result_status: str
    task_result_message: str
    effective_inputs: dict[str, dict[str, Any]]
    outputs: dict[str, dict[str, Any]]
    quality_metrics: dict[str, float]
    gate: list[GateRowFacts]
    applied_quality_gates: list[dict[str, Any]]
    artifacts: ArtifactCounts
    omitted_non_scalar_or_extra_parameters: int


class ReviewerVerdictFacts(TypedDict):
    """A person's verdict on an evaluation."""

    username: str
    agree: bool | None
    note: str | None
    updated_at: datetime | None


class EvaluationFacts(TypedDict):
    """What an evaluation record says, without the evaluator's raw output."""

    evaluation_id: str
    run_id: str
    task_id: str
    status: str
    completed_at: datetime | None
    evaluator_model: str | None
    diagnosis: dict[str, JsonScalar]
    error_recorded: bool
    reviewer_verdicts: list[ReviewerVerdictFacts]


def event_time(value: datetime | None) -> datetime:
    """An event time in UTC; every source record of an event has its time."""
    return cast("datetime", audit_utc(value))


def snapshot_value(snapshot: Mapping[str, object] | None) -> JsonScalar:
    """The scalar value a parameter snapshot recorded, or None without one."""
    if snapshot is None:
        return None
    value = scalar(snapshot.get("value"))
    return value if isinstance(value, bool | int | float | str) else None


class SessionAuditRecords:
    """Every record of one session the timeline reads, loaded once with batched queries."""

    def __init__(self, session: AgentSessionDocument) -> None:
        project_id = session.project_id
        session_id = session.session_id
        scope = {"project_id": project_id, "session_id": session_id}
        self.session = session
        self.execution_links = resolve_chip_links(project_id, session.chip_id)
        self.actions = cast(
            "list[AgentActionDocument]",
            AgentActionDocument.find(scope, sort=[("created_at", SortDirection.ASCENDING)]).run(),
        )
        self.commits = cast(
            "list[AgentCandidateCommitDocument]", AgentCandidateCommitDocument.find(scope).run()
        )
        self.set_commits = cast(
            "list[AgentCandidateSetCommitDocument]",
            AgentCandidateSetCommitDocument.find(scope).run(),
        )
        self.interventions = cast(
            "list[AgentInterventionDocument]", AgentInterventionDocument.find(scope).run()
        )
        self.decisions = cast(
            "list[AgentDecisionDocument]",
            AgentDecisionDocument.find(
                scope, sort=[("recorded_at", SortDirection.ASCENDING)]
            ).run(),
        )
        self.executions = self._load_executions(project_id)
        self.task_results = self._load_task_results(project_id)
        self.evaluations = self._load_evaluations(project_id)

    def _load_executions(self, project_id: str) -> dict[str, ExecutionHistoryDocument]:
        # operation_id is the Prefect flow run id; older actions stored the QDash execution
        # id there or in execution_id.
        operation_ids = sorted({a.operation_id for a in self.actions if given(a.operation_id)})
        execution_ids = sorted({a.execution_id for a in self.actions if given(a.execution_id)})
        executions: dict[str, ExecutionHistoryDocument] = {}
        if not operation_ids and not execution_ids:
            return executions
        found = cast(
            "list[ExecutionHistoryDocument]",
            ExecutionHistoryDocument.find(
                {
                    "project_id": project_id,
                    "$or": [
                        {"note.flow_run_id": {"$in": operation_ids}},
                        {"execution_id": {"$in": operation_ids + execution_ids}},
                    ],
                }
            ).run(),
        )
        # The order the Execution grouping resolves in (``agent_execution_links``): a flow
        # run id several executions carry names the earliest, never the database's order.
        found.sort(
            key=lambda e: (utc(e.start_at) or datetime.min.replace(tzinfo=UTC), e.execution_id)
        )
        for execution in found:
            executions[execution.execution_id] = execution
        for execution in found:
            flow_run_id = (execution.note or {}).get("flow_run_id")
            if isinstance(flow_run_id, str):
                executions.setdefault(flow_run_id, execution)
        return executions

    def _load_task_results(self, project_id: str) -> dict[str, TaskResultHistoryDocument]:
        """The task result of each single-qubit task action, keyed by action id."""
        result_execution_ids = sorted(
            {
                execution_id
                for execution_id in (self.execution_id_of(action) for action in self.actions)
                if given(execution_id)
            }
        )
        by_key: dict[tuple[str, str, str], TaskResultHistoryDocument] = {}
        if result_execution_ids:
            results = cast(
                "list[TaskResultHistoryDocument]",
                TaskResultHistoryDocument.find(
                    {"project_id": project_id, "execution_id": {"$in": result_execution_ids}},
                    sort=[("end_at", SortDirection.ASCENDING)],
                ).run(),
            )
            for result in results:
                # Ascending end_at, so the latest result of a task on a qubit wins, as the
                # candidate reader picks it.
                by_key[(result.execution_id, result.name, result.qid)] = result
        task_results: dict[str, TaskResultHistoryDocument] = {}
        for action in self.actions:
            execution_id = self.execution_id_of(action)
            if execution_id is None or not given(action.task_name) or len(action.qids) != 1:
                continue
            matched = by_key.get((execution_id, action.task_name, action.qids[0]))
            if matched is not None and matched.chip_id == self.session.chip_id:
                task_results[action.action_id] = matched
        return task_results

    def _load_evaluations(self, project_id: str) -> list[EvaluationDocument]:
        task_ids = sorted({result.task_id for result in self.task_results.values()})
        if not task_ids:
            return []
        return cast(
            "list[EvaluationDocument]",
            EvaluationDocument.find(
                {"project_id": project_id, "task_id": {"$in": task_ids}},
                sort=[("requested_at", SortDirection.ASCENDING)],
            ).run(),
        )

    def execution_of(self, action: AgentActionDocument) -> ExecutionHistoryDocument | None:
        link = self.execution_links.by_action.get(action.action_id)
        return self.executions.get(link.execution_id) if link is not None else None

    def execution_id_of(self, action: AgentActionDocument) -> str | None:
        """The execution attributed to this action by the shared ownership resolver."""
        link = self.execution_links.by_action.get(action.action_id)
        return link.execution_id if link is not None else None


def gate_rows(
    session: AgentSessionDocument, action_id: str, result: TaskResultHistoryDocument
) -> list[GateRowFacts]:
    """The session's quality gate verdict on each output of a completed task result."""
    if result.status != "completed":
        return []
    rows = AgentSessionService.gate_task_result(session, action_id, result)
    return [
        GateRowFacts(
            parameter_name=row.parameter_name,
            value=row.value,
            error=row.error,
            unit=row.unit,
            accepted=row.accepted,
            acceptance_basis=(
                row.acceptance_basis.value if row.acceptance_basis is not None else None
            ),
            rejection=row.rejection.value if row.rejection is not None else None,
            reason=bounded_text(row.reason, 300),
            minimum=row.minimum,
            maximum=row.maximum,
        )
        for row in rows[:MAX_PARAMETERS]
    ]


def measurement_facts(
    records: SessionAuditRecords, action: AgentActionDocument
) -> tuple[MeasurementFacts, list[str]]:
    """What QDash's records say about one action's measurement, and what they do not hold."""
    missing: list[str] = []
    execution = records.execution_of(action)
    result = records.task_results.get(action.action_id)
    conflict = records.execution_links.unlinked.get(action.action_id)
    if conflict is not None:
        missing.append(f"execution_link_{conflict.reason}")
    execution_status = execution.status if execution is not None else action.execution_status
    facts = MeasurementFacts(
        dispatch_status=action.execution_status,
        execution_status=execution_status,
        execution_id=records.execution_id_of(action),
        operation_id=action.operation_id,
        requested_overrides=dict(action.parameter_overrides),
    )
    if action.metadata.get("execution_error"):
        # The dispatch error text can carry transport details; the audit keeps only the fact.
        facts["dispatch_error_recorded"] = True
    if action.metadata.get("source_execution_id"):
        facts["source_execution_id"] = action.metadata["source_execution_id"]
    if execution is not None:
        facts["started_at"] = audit_utc(execution.start_at)
        facts["finished_at"] = audit_utc(execution.end_at)
    elif given(action.operation_id) and not given(action.execution_id):
        missing.append("execution")
    if result is None:
        if execution_status in {"completed", "failed"}:
            missing.append("task_result")
        return facts, missing
    effective, dropped_inputs = parameters(result.input_parameters)
    outputs, dropped_outputs = parameters(result.output_parameters)
    facts["task_id"] = result.task_id
    facts["task_result_status"] = result.status
    facts["task_result_message"] = bounded_text(result.message, 300)
    facts["effective_inputs"] = effective
    facts["outputs"] = outputs
    facts["quality_metrics"] = {
        name: value
        for name, value in sorted(result.quality_metrics.items())
        if math.isfinite(value)
    }
    facts["gate"] = gate_rows(records.session, action.action_id, result)
    # The quality gates of the session that apply to this task's result.
    facts["applied_quality_gates"] = [
        gate.model_dump(mode="json")
        for gate in records.session.policy.quality_gates_for(result.name)
    ]
    facts["artifacts"] = ArtifactCounts(
        task_result_path=f"/tasks/{result.task_id}/result",
        figures=len(result.figure_path),
        interactive_figures=len(result.json_figure_path),
        raw_data_files=len(result.raw_data_path),
    )
    if dropped_inputs or dropped_outputs:
        facts["omitted_non_scalar_or_extra_parameters"] = dropped_inputs + dropped_outputs
    return facts, missing


def evaluation_facts(evaluation: EvaluationDocument) -> EvaluationFacts:
    """An evaluation's status, model, scalar diagnosis, and reviewer verdicts."""
    diagnosis: dict[str, JsonScalar] = {}
    output = evaluation.output
    if output is not None and isinstance(output.diagnosis, dict):
        for key, value in list(output.diagnosis.items())[:20]:
            kept = scalar(value)
            if kept is not None:
                diagnosis[key] = kept
    return EvaluationFacts(
        evaluation_id=evaluation.evaluation_id,
        run_id=evaluation.run_id,
        task_id=evaluation.task_id,
        status=evaluation.status,
        completed_at=audit_utc(evaluation.completed_at),
        evaluator_model=output.model if output is not None else None,
        diagnosis=diagnosis,
        error_recorded=bool(evaluation.error),
        reviewer_verdicts=[
            ReviewerVerdictFacts(
                username=verdict.username,
                agree=verdict.agree,
                note=bounded_text(verdict.note, 300) if given(verdict.note) else None,
                updated_at=audit_utc(verdict.updated_at),
            )
            for verdict in evaluation.verdicts[:20]
        ],
    )
