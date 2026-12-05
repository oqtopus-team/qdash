"""Record loading for a calibration session's audit.

Loads the session and every record its audit reads (calibration runs, decisions, agent
sessions, the step executions of each run, and their task results) in batched queries, and turns
stored run specs and task results into the plain facts the audit shows. Nothing here
validates, writes, or projects events.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from fastapi import HTTPException, status

from qdash.api.services.audit_timeline import scalar, scalar_parameters, utc
from qdash.datamodel.calibration_session import CalibrationRunKind
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.calibration_session import (
    CalibrationDecisionDocument,
    CalibrationPipelineRunDocument,
    CalibrationSessionDocument,
)
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.datamodel.calibration_session import CalibrationPipelineRunStatus

# Task result fields the audit reads.
TASK_FIELDS = {
    "_id": 0,
    "task_id": 1,
    "name": 1,
    "status": 1,
    "qid": 1,
    "chip_id": 1,
    "execution_id": 1,
    "start_at": 1,
    "end_at": 1,
    "elapsed_time": 1,
    "output_parameters": 1,
    "run_parameters": 1,
}
# Sort key for a record without a time: before every recorded one.
EPOCH = datetime.min.replace(tzinfo=UTC)


class RequestedTaskCall(TypedDict):
    """One task call of a stored spec, with the run parameters it requested as scalars."""

    step: str
    task_name: str
    call_id: str | None
    run: dict[str, Any]


class TaskFacts(TypedDict):
    """A task result's identity, status, executed run parameters, and outputs."""

    task_id: str
    name: str | None
    qid: str | None
    status: str | None
    execution_id: str | None
    elapsed_seconds: float | None
    executed_run_parameters: dict[str, dict[str, Any]]
    outputs: dict[str, dict[str, Any]]
    omitted_non_scalar_or_extra_parameters: NotRequired[int]


class AuditExecutionNoteProjection(TypedDict, total=False):
    """The note fields of a step execution the audit reads."""

    flow_run_id: str | None
    calibration_run_id: str | None
    step_index: int | None


class AuditExecutionProjection(TypedDict):
    """A step execution as the audit projects it; every field but the id may be absent."""

    execution_id: str
    status: NotRequired[str | None]
    start_at: NotRequired[datetime | None]
    end_at: NotRequired[datetime | None]
    note: NotRequired[AuditExecutionNoteProjection | None]


class AuditTaskProjection(TypedDict):
    """A task result projected to ``TASK_FIELDS``; every field but the id may be absent."""

    task_id: str
    name: NotRequired[str | None]
    status: NotRequired[str | None]
    qid: NotRequired[str | None]
    chip_id: NotRequired[str | None]
    execution_id: NotRequired[str | None]
    start_at: NotRequired[datetime | None]
    end_at: NotRequired[datetime | None]
    elapsed_time: NotRequired[float | None]
    output_parameters: NotRequired[dict[str, Any] | None]
    run_parameters: NotRequired[dict[str, Any] | None]


def load_session(project_id: str, calibration_session_id: str) -> CalibrationSessionDocument:
    """The calibration session of the project, or 404."""
    doc = cast(
        "CalibrationSessionDocument | None",
        CalibrationSessionDocument.find_one(
            {"project_id": project_id, "calibration_session_id": calibration_session_id}
        ).run(),
    )
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Calibration session '{calibration_session_id}' not found",
        )
    return doc


def run_dispatch_status(run: CalibrationPipelineRunDocument) -> CalibrationPipelineRunStatus:
    """The run's dispatch status with staleness applied, as every other read reports it."""
    from qdash.api.services.calibration_session_service import dispatch_status

    return dispatch_status(run)


def run_target_qids(run: CalibrationPipelineRunDocument | Mapping[str, Any]) -> list[str]:
    """The qubits QDash resolved for a dispatched run, from its stored dispatch response."""
    response = run.get("response") if isinstance(run, Mapping) else run.response
    targets = (response or {}).get("targets") or {}
    qids = targets.get("qids") if isinstance(targets, dict) else None
    return [str(qid) for qid in qids] if isinstance(qids, list) else []


def number(value: Any) -> float | None:
    """A numeric value as a float; None for a boolean or a non-number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def param_value(entry: Any) -> Any:
    """A stored parameter's scalar value, from a ``{"value": ...}`` entry or a bare value."""
    if isinstance(entry, dict):
        return scalar(entry.get("value"))
    return scalar(entry)


def requested_task_calls(spec: Mapping[str, Any] | None) -> list[RequestedTaskCall]:
    """Each task call of a stored spec with the run parameters it requested, as scalars."""
    calls: list[RequestedTaskCall] = []
    for index, step in enumerate((spec or {}).get("steps") or []):
        if not isinstance(step, dict):
            continue
        for task in step.get("tasks") or []:
            if isinstance(task, str):
                task = {"name": task}  # noqa: PLW2901 - a task named without settings
            if not isinstance(task, dict):
                continue
            raw_run = task.get("run")
            run: dict[str, Any] = raw_run if isinstance(raw_run, dict) else {}
            calls.append(
                {
                    "step": step.get("step_name") or step.get("name") or f"steps[{index}]",
                    "task_name": str(task.get("name") or ""),
                    "call_id": task.get("call_id"),
                    "run": {key: param_value(value) for key, value in sorted(run.items())},
                }
            )
    return calls


def task_facts(task: AuditTaskProjection) -> TaskFacts:
    """A task result's identity, status, executed run parameters, and outputs, as scalars."""
    outputs, dropped_outputs = scalar_parameters(task.get("output_parameters"))
    executed, dropped_run = scalar_parameters(task.get("run_parameters"))
    facts: TaskFacts = {
        "task_id": str(task["task_id"]),
        "name": task.get("name"),
        "qid": task.get("qid"),
        "status": task.get("status"),
        "execution_id": task.get("execution_id"),
        "elapsed_seconds": number(task.get("elapsed_time")),
        "executed_run_parameters": executed,
        "outputs": outputs,
    }
    if dropped_outputs or dropped_run:
        facts["omitted_non_scalar_or_extra_parameters"] = dropped_outputs + dropped_run
    return facts


class CalibrationAuditRecords:
    """Every record of one calibration session its audit reads, in batched queries."""

    def __init__(self, session: CalibrationSessionDocument) -> None:
        project_id, chip_id = session.project_id, session.chip_id
        scope = {"project_id": project_id, "calibration_session_id": session.calibration_session_id}
        self.session = session
        # An agent action's run is audited through its agent session.
        self.runs = cast(
            "list[CalibrationPipelineRunDocument]",
            CalibrationPipelineRunDocument.find(
                {**scope, "run_kind": {"$ne": CalibrationRunKind.AGENT_ACTION.value}},
                sort=[
                    ("requested_at", SortDirection.ASCENDING),
                    ("run_id", SortDirection.ASCENDING),
                ],
            ).run(),
        )
        self.decisions = cast(
            "list[CalibrationDecisionDocument]",
            CalibrationDecisionDocument.find(
                scope,
                sort=[
                    ("recorded_at", SortDirection.ASCENDING),
                    ("quota_slot", SortDirection.ASCENDING),
                ],
            ).run(),
        )
        self.agents = cast(
            "list[AgentSessionDocument]",
            AgentSessionDocument.find(
                scope,
                sort=[
                    ("created_at", SortDirection.ASCENDING),
                    ("session_id", SortDirection.ASCENDING),
                ],
            ).run(),
        )
        # Step executions of each run: those the worker stamped with the run, or, for a run
        # recorded before the stamp existed, those of its flow run.
        by_id = {run.run_id: run for run in self.runs}
        by_flow = {
            run.flow_run_id: run
            for run in self.runs
            if run.flow_run_id is not None and run.flow_run_id != ""
        }
        self.flows: dict[str, list[AuditExecutionProjection]] = defaultdict(list)
        if by_id:
            run_clauses: list[dict[str, Any]] = [
                {"note.calibration_run_id": {"$in": sorted(by_id)}}
            ]
            if by_flow:
                run_clauses.append(
                    {
                        "note.flow_run_id": {"$in": sorted(by_flow)},
                        "note.calibration_run_id": {"$exists": False},
                    }
                )
            executions = cast(
                "Iterable[AuditExecutionProjection]",
                ExecutionHistoryDocument.get_motor_collection().find(
                    {"project_id": project_id, "chip_id": chip_id, "$or": run_clauses},
                    {
                        "_id": 0,
                        "execution_id": 1,
                        "status": 1,
                        "start_at": 1,
                        "end_at": 1,
                        "note.flow_run_id": 1,
                        "note.calibration_run_id": 1,
                        "note.step_index": 1,
                    },
                ),
            )
            for doc in executions:
                note: AuditExecutionNoteProjection = doc.get("note") or {}
                # The stamp names the run; only an execution without one is found by its flow run.
                stamp = note.get("calibration_run_id")
                run = (
                    by_id.get(str(stamp))
                    if stamp is not None and stamp != ""
                    else by_flow.get(str(note.get("flow_run_id") or ""))
                )
                if run is not None:
                    self.flows[run.run_id].append(doc)
        for docs in self.flows.values():
            docs.sort(key=lambda doc: (utc(doc.get("start_at")) or EPOCH, doc["execution_id"]))
        execution_ids = sorted(
            {str(e["execution_id"]) for docs in self.flows.values() for e in docs}
        )
        cited = sorted({task_id for d in self.decisions for task_id in d.evidence_task_ids})
        clauses: list[dict[str, Any]] = []
        if execution_ids:
            clauses.append({"execution_id": {"$in": execution_ids}})
        if cited:
            clauses.append({"task_id": {"$in": cited}})
        self.tasks_by_execution: dict[str, list[AuditTaskProjection]] = defaultdict(list)
        self.tasks: dict[str, AuditTaskProjection] = {}
        if clauses:
            tasks = cast(
                "Iterable[AuditTaskProjection]",
                TaskResultHistoryDocument.get_motor_collection().find(
                    {"project_id": project_id, "chip_id": chip_id, "$or": clauses},
                    TASK_FIELDS,
                    sort=[("start_at", 1), ("task_id", 1)],
                ),
            )
            for task in tasks:
                self.tasks[str(task["task_id"])] = task
                self.tasks_by_execution[str(task.get("execution_id"))].append(task)

    def executions_of(self, run: CalibrationPipelineRunDocument) -> list[AuditExecutionProjection]:
        """The run's step executions, by start time."""
        return list(self.flows.get(run.run_id, []))

    def run_tasks(self, run: CalibrationPipelineRunDocument) -> list[AuditTaskProjection]:
        """The task results of the run's executions, execution by execution."""
        return [
            task
            for execution in self.executions_of(run)
            for task in self.tasks_by_execution.get(str(execution["execution_id"]), [])
        ]
