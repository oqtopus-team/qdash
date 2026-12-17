"""The runs and agent sessions started in calibration sessions, as the API services read them.

A calibration session's children name it in their own records: a run in
``calibration_session_id`` of its run record, an agent session in its session record. An agent
action's run is shown, counted, and checked through its agent session, so the "listed" reads
here leave it out. The projected reads serve the Execution list, which relates every execution
of a chip to its calibration session in a bounded number of queries.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - TypedDict fields are resolved at runtime
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from qdash.datamodel.calibration_session import CalibrationPipelineRunStatus, CalibrationRunKind
from qdash.datamodel.run import RunDispatchStatus
from qdash.dbmodel.agent_session import AgentSessionDocument
from qdash.dbmodel.calibration_session import CalibrationPipelineRunDocument
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

# Runs a session lists, counts, and checks before closing.
_LISTED_RUNS = {"run_kind": {"$ne": CalibrationRunKind.AGENT_ACTION.value}}


class CalibrationRunProjection(TypedDict):
    """A calibration pipeline run projected to the fields its Execution list row shows."""

    run_id: str
    calibration_session_id: str
    flow_run_id: NotRequired[str | None]
    status: NotRequired[str | None]
    pipeline_name: NotRequired[str | None]
    run_kind: NotRequired[str | None]
    run_name: NotRequired[str | None]
    trigger: NotRequired[str | None]
    requested_by: NotRequired[str | None]
    requested_at: NotRequired[datetime | None]
    updated_at: NotRequired[datetime | None]
    reported_origin: NotRequired[dict[str, Any] | None]
    # Only ``response.targets`` is projected.
    response: NotRequired[dict[str, Any] | None]
    decision_id: NotRequired[str | None]


class RunLinkRow(TypedDict):
    """A run projected to what relates an execution to its calibration session."""

    run_id: str
    chip_id: str
    calibration_session_id: NotRequired[str | None]
    flow_run_id: NotRequired[str | None]


class AgentAdmissionRow(TypedDict):
    """An agent session projected to its chip and calibration session admission."""

    session_id: str
    chip_id: NotRequired[str | None]
    calibration_session_id: NotRequired[str | None]
    calibration_admission: NotRequired[str | None]


class RunExecutionNoteRow(TypedDict, total=False):
    """The note fields that relate a step execution to its run."""

    flow_run_id: str | None
    calibration_run_id: str | None


class RunExecutionRow(TypedDict):
    """A step execution of a run, projected for the Execution list."""

    execution_id: str
    status: NotRequired[str | None]
    start_at: NotRequired[datetime | None]
    end_at: NotRequired[datetime | None]
    note: NotRequired[RunExecutionNoteRow | None]


_RUN_ROW_FIELDS = {
    "_id": 0,
    "run_id": 1,
    "calibration_session_id": 1,
    "flow_run_id": 1,
    "status": 1,
    "pipeline_name": 1,
    "run_kind": 1,
    "run_name": 1,
    "trigger": 1,
    "requested_by": 1,
    "requested_at": 1,
    "updated_at": 1,
    "reported_origin": 1,
    "response.targets": 1,
    "decision_id": 1,
}
_RUN_LINK_FIELDS = {
    "_id": 0,
    "run_id": 1,
    "calibration_session_id": 1,
    "chip_id": 1,
    "flow_run_id": 1,
}


def run_execution_clauses(
    run_ids: Sequence[str], flow_run_ids: Sequence[str]
) -> list[dict[str, Any]]:
    """The ``$or`` clauses of the step executions of these runs.

    The worker stamps ``note.calibration_run_id`` on each; a run recorded before that note
    existed is found by its flow run, and only an execution without the stamp is.
    """
    clauses: list[dict[str, Any]] = [{"note.calibration_run_id": {"$in": list(run_ids)}}]
    if flow_run_ids:
        clauses.append(
            {
                "note.flow_run_id": {"$in": list(flow_run_ids)},
                "note.calibration_run_id": {"$exists": False},
            }
        )
    return clauses


# -- Runs of one session --------------------------------------------------------------------


def _session_scope(project_id: str, calibration_session_id: str) -> dict[str, Any]:
    return {"project_id": project_id, "calibration_session_id": calibration_session_id}


def list_session_runs(
    project_id: str, calibration_session_id: str
) -> list[CalibrationPipelineRunDocument]:
    """Every run of the session, agent actions included, oldest request first."""
    return (
        CalibrationPipelineRunDocument.find(_session_scope(project_id, calibration_session_id))
        .sort([("requested_at", SortDirection.ASCENDING)])
        .run()
    )


def list_unrejected_runs(
    project_id: str, calibration_session_id: str
) -> list[CalibrationPipelineRunDocument]:
    """The session's listed runs that were not rejected, oldest request first."""
    return (
        CalibrationPipelineRunDocument.find(
            {
                **_session_scope(project_id, calibration_session_id),
                **_LISTED_RUNS,
                "status": {"$ne": CalibrationPipelineRunStatus.REJECTED.value},
            }
        )
        .sort([("requested_at", SortDirection.ASCENDING)])
        .run()
    )


def list_recent_runs(
    project_id: str, calibration_session_id: str, limit: int
) -> list[CalibrationPipelineRunDocument]:
    """The session's ``limit`` most recently requested listed runs, newest first."""
    return (
        CalibrationPipelineRunDocument.find(
            {**_session_scope(project_id, calibration_session_id), **_LISTED_RUNS}
        )
        .sort([("requested_at", SortDirection.DESCENDING)])
        .limit(limit)
        .run()
    )


def count_listed_runs(project_id: str, calibration_session_id: str) -> int:
    """How many listed runs the session has."""
    return CalibrationPipelineRunDocument.find(
        {**_session_scope(project_id, calibration_session_id), **_LISTED_RUNS}
    ).count()


def reject_unlaunched_run(run_id: str, reservation_id: str, *, error: str, at: datetime) -> None:
    """Record a run as rejected while the attempt holding this reservation still dispatches it.

    A run another attempt holds, or one already settled, is left alone.
    """
    CalibrationPipelineRunDocument.get_collection().update_one(
        {
            "run_id": run_id,
            "reservation_id": reservation_id,
            "status": CalibrationPipelineRunStatus.DISPATCHING.value,
        },
        {
            "$set": {
                "status": CalibrationPipelineRunStatus.REJECTED.value,
                "error": error,
                "updated_at": at,
            }
        },
    )


def record_flow_end(
    run: CalibrationPipelineRunDocument, end_state: str | None, observed_at: datetime
) -> None:
    """Record the end state a read of a dispatched run's flow run found (None clears it).

    Only while the run still names the same flow run.
    """
    update = (
        {"flow_end_state": None, "flow_end_observed_at": None}
        if end_state is None
        else {"flow_end_state": end_state, "flow_end_observed_at": observed_at}
    )
    CalibrationPipelineRunDocument.get_collection().update_one(
        {
            "project_id": run.project_id,
            "run_id": run.run_id,
            "flow_run_id": run.flow_run_id,
            "status": RunDispatchStatus.DISPATCHED.value,
        },
        {"$set": update},
    )


# -- Agent sessions of one session ----------------------------------------------------------


def list_session_agents(project_id: str, calibration_session_id: str) -> list[AgentSessionDocument]:
    """Every agent session of the calibration session, oldest first."""
    return (
        AgentSessionDocument.find(_session_scope(project_id, calibration_session_id))
        .sort([("created_at", SortDirection.ASCENDING)])
        .run()
    )


def list_recent_agents(
    project_id: str, calibration_session_id: str, limit: int
) -> list[AgentSessionDocument]:
    """The calibration session's ``limit`` most recent agent sessions, newest first."""
    return (
        AgentSessionDocument.find(_session_scope(project_id, calibration_session_id))
        .sort([("created_at", SortDirection.DESCENDING)])
        .limit(limit)
        .run()
    )


def count_agents(project_id: str, calibration_session_id: str) -> int:
    """How many agent sessions the calibration session has."""
    return AgentSessionDocument.find(_session_scope(project_id, calibration_session_id)).count()


def find_agent(
    project_id: str, session_id: str, *, reservation_id: str | None = None
) -> AgentSessionDocument | None:
    """The project's agent session, or None; with ``reservation_id``, only the one it holds."""
    query: dict[str, Any] = {"project_id": project_id, "session_id": session_id}
    if reservation_id is not None:
        query["calibration_reservation_id"] = reservation_id
    return AgentSessionDocument.find_one(query).run()


# -- Projections for the Execution list -----------------------------------------------------


def list_chip_session_runs(
    project_id: str, chip_id: str, calibration_session_ids: Sequence[str]
) -> list[CalibrationRunProjection]:
    """The listed runs of these sessions on the chip, projected for list rows, in one query."""
    return list(
        cast(
            "Iterable[CalibrationRunProjection]",
            CalibrationPipelineRunDocument.get_collection().find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "calibration_session_id": {"$in": list(calibration_session_ids)},
                    **_LISTED_RUNS,
                },
                _RUN_ROW_FIELDS,
            ),
        )
    )


def list_chip_run_executions(
    project_id: str, chip_id: str, run_ids: Sequence[str], flow_run_ids: Sequence[str]
) -> list[RunExecutionRow]:
    """The step executions of these runs on the chip (``run_execution_clauses``), one query."""
    return list(
        cast(
            "Iterable[RunExecutionRow]",
            ExecutionHistoryDocument.get_collection().find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "$or": run_execution_clauses(run_ids, flow_run_ids),
                },
                {
                    "_id": 0,
                    "execution_id": 1,
                    "status": 1,
                    "start_at": 1,
                    "end_at": 1,
                    "note.flow_run_id": 1,
                    "note.calibration_run_id": 1,
                },
            ),
        )
    )


def list_run_links(project_id: str, run_ids: Sequence[str]) -> list[RunLinkRow]:
    """The project's listed runs with these IDs, projected for relations, in one query."""
    return list(
        cast(
            "Iterable[RunLinkRow]",
            CalibrationPipelineRunDocument.get_collection().find(
                {"project_id": project_id, "run_id": {"$in": list(run_ids)}, **_LISTED_RUNS},
                _RUN_LINK_FIELDS,
            ),
        )
    )


def list_flow_run_links(project_id: str, flow_run_ids: Sequence[str]) -> list[RunLinkRow]:
    """The project's listed runs of these flow runs, projected for relations, in one query."""
    return list(
        cast(
            "Iterable[RunLinkRow]",
            CalibrationPipelineRunDocument.get_collection().find(
                {
                    "project_id": project_id,
                    "flow_run_id": {"$in": list(flow_run_ids)},
                    **_LISTED_RUNS,
                },
                _RUN_LINK_FIELDS,
            ),
        )
    )


def list_agent_admissions(project_id: str, session_ids: Sequence[str]) -> list[AgentAdmissionRow]:
    """The project's agent sessions with these IDs and their admissions, in one query."""
    return list(
        cast(
            "Iterable[AgentAdmissionRow]",
            AgentSessionDocument.get_collection().find(
                {"project_id": project_id, "session_id": {"$in": list(session_ids)}},
                {
                    "_id": 0,
                    "session_id": 1,
                    "chip_id": 1,
                    "calibration_session_id": 1,
                    "calibration_admission": 1,
                },
            ),
        )
    )


__all__ = [
    "AgentAdmissionRow",
    "CalibrationRunProjection",
    "RunExecutionNoteRow",
    "RunExecutionRow",
    "RunLinkRow",
    "count_agents",
    "count_listed_runs",
    "find_agent",
    "list_agent_admissions",
    "list_chip_run_executions",
    "list_chip_session_runs",
    "list_flow_run_links",
    "list_recent_agents",
    "list_recent_runs",
    "list_run_links",
    "list_session_agents",
    "list_session_runs",
    "list_unrejected_runs",
    "record_flow_end",
    "reject_unlaunched_run",
    "run_execution_clauses",
]
