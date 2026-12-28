"""Projected reads that link agent sessions to the executions their actions dispatched.

A link is resolved from three bounded reads: a chip's agent sessions, their authorized
``run_task`` actions that name an operation or execution, and the chip's executions those
names resolve to. Each read projects only identifiers, times, and statuses, so its cost grows
with the chip's agent sessions and measurements, not with its other executions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.calibration.agent_session import AgentActionDocument, AgentSessionDocument
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime


class AgentSessionInfoProjection(TypedDict):
    """An agent session projected to ``_SESSION_FIELDS``."""

    session_id: str
    status: str
    created_at: NotRequired[datetime | None]
    expires_at: NotRequired[datetime | None]
    created_by: NotRequired[str | None]
    # The stored ``AgentModelIdentity`` as a raw dict.
    model: NotRequired[dict[str, Any] | None]
    calibration_session_id: NotRequired[str | None]
    calibration_admission: NotRequired[str | None]


class AgentSessionStatusProjection(TypedDict):
    """An agent session projected to its status and expiry."""

    status: str
    expires_at: NotRequired[datetime | None]


class AgentActionLinkProjection(TypedDict):
    """An agent action projected to ``_ACTION_FIELDS``."""

    action_id: str
    session_id: str
    operation_id: NotRequired[str | None]
    execution_id: NotRequired[str | None]
    created_at: NotRequired[datetime | None]
    state_version_before: NotRequired[int | None]


class ExecutionLinkNoteProjection(TypedDict, total=False):
    """The note field of an execution a link resolves through."""

    flow_run_id: str | None


class ExecutionLinkProjection(TypedDict):
    """An execution projected to the fields a link resolves and reports."""

    execution_id: str
    note: NotRequired[ExecutionLinkNoteProjection | None]
    status: NotRequired[str | None]
    start_at: NotRequired[datetime | None]


_ACTION_FIELDS = {
    "_id": 0,
    "action_id": 1,
    "session_id": 1,
    "operation_id": 1,
    "execution_id": 1,
    "created_at": 1,
    "state_version_before": 1,
}

_SESSION_FIELDS = {
    "session_id": 1,
    "created_at": 1,
    "status": 1,
    "expires_at": 1,
    "created_by": 1,
    "model": 1,
    # The calibration session an admitted session belongs to, for the grouped list.
    "calibration_session_id": 1,
    "calibration_admission": 1,
}


def _measurement_query(project_id: str) -> dict[str, str]:
    """The project's authorized ``run_task`` actions: the ones that dispatch an execution."""
    return {
        "project_id": project_id,
        "action_type": AgentActionType.RUN_TASK.value,
        "decision": AgentActionDecision.AUTHORIZED.value,
    }


class MongoAgentExecutionLinkRepository:
    """Read the sessions, actions, and executions an agent execution link resolves from."""

    def list_chip_sessions(self, project_id: str, chip_id: str) -> list[AgentSessionInfoProjection]:
        """Every agent session of the chip, projected to its link fields."""
        return list(
            cast(
                "Iterable[AgentSessionInfoProjection]",
                AgentSessionDocument.get_collection().find(
                    {"project_id": project_id, "chip_id": chip_id}, {"_id": 0, **_SESSION_FIELDS}
                ),
            )
        )

    def list_sessions(
        self, project_id: str, chip_id: str, session_ids: Sequence[str]
    ) -> list[AgentSessionInfoProjection]:
        """The chip's agent sessions with these IDs, projected to their link fields."""
        return list(
            cast(
                "Iterable[AgentSessionInfoProjection]",
                AgentSessionDocument.get_collection().find(
                    {
                        "project_id": project_id,
                        "chip_id": chip_id,
                        "session_id": {"$in": list(session_ids)},
                    },
                    {"_id": 0, **_SESSION_FIELDS},
                ),
            )
        )

    def find_session_status(
        self, project_id: str, session_id: str
    ) -> AgentSessionStatusProjection | None:
        """The status and expiry of the project's agent session, or None."""
        return cast(
            "AgentSessionStatusProjection | None",
            AgentSessionDocument.get_collection().find_one(
                {"project_id": project_id, "session_id": session_id},
                {"_id": 0, "status": 1, "expires_at": 1},
            ),
        )

    def list_dispatching_actions(
        self, project_id: str, session_ids: Sequence[str]
    ) -> list[AgentActionLinkProjection]:
        """The sessions' measurement actions that name an operation or an execution."""
        return list(
            cast(
                "Iterable[AgentActionLinkProjection]",
                AgentActionDocument.get_collection().find(
                    {
                        **_measurement_query(project_id),
                        "session_id": {"$in": list(session_ids)},
                        "$or": [{"operation_id": {"$ne": None}}, {"execution_id": {"$ne": None}}],
                    },
                    _ACTION_FIELDS,
                ),
            )
        )

    def list_actions_naming(
        self, project_id: str, *, operation_ids: Sequence[str], execution_id: str
    ) -> list[AgentActionLinkProjection]:
        """The project's measurement actions whose operation is one of ``operation_ids``,
        or whose execution is ``execution_id``."""
        return list(
            cast(
                "Iterable[AgentActionLinkProjection]",
                AgentActionDocument.get_collection().find(
                    {
                        **_measurement_query(project_id),
                        "$or": [
                            {"operation_id": {"$in": list(operation_ids)}},
                            {"execution_id": execution_id},
                        ],
                    },
                    _ACTION_FIELDS,
                ),
            )
        )

    def list_chip_executions(
        self,
        project_id: str,
        chip_id: str,
        operation_ids: Sequence[str],
        execution_ids: Sequence[str],
    ) -> list[ExecutionLinkProjection]:
        """Executions on the chip whose flow run is an operation, or whose ID is either key.

        In storage order; the caller orders them.
        """
        return list(
            cast(
                "Iterable[ExecutionLinkProjection]",
                ExecutionHistoryDocument.get_collection().find(
                    {
                        "project_id": project_id,
                        "chip_id": chip_id,
                        "$or": [
                            {"note.flow_run_id": {"$in": list(operation_ids)}},
                            {"execution_id": {"$in": [*operation_ids, *execution_ids]}},
                        ],
                    },
                    {
                        "_id": 0,
                        "execution_id": 1,
                        "note.flow_run_id": 1,
                        "status": 1,
                        "start_at": 1,
                    },
                ),
            )
        )

    def list_executions_elsewhere(
        self, project_id: str, chip_id: str, keys: Sequence[str]
    ) -> list[ExecutionLinkProjection]:
        """The project's executions on other chips whose ID or flow run is one of ``keys``.

        Only ``execution_id`` and ``note.flow_run_id`` are read.
        """
        return list(
            cast(
                "Iterable[ExecutionLinkProjection]",
                ExecutionHistoryDocument.get_collection().find(
                    {
                        "project_id": project_id,
                        "chip_id": {"$ne": chip_id},
                        "$or": [
                            {"note.flow_run_id": {"$in": list(keys)}},
                            {"execution_id": {"$in": list(keys)}},
                        ],
                    },
                    {"_id": 0, "execution_id": 1, "note.flow_run_id": 1},
                ),
            )
        )


__all__ = [
    "AgentActionLinkProjection",
    "AgentSessionInfoProjection",
    "AgentSessionStatusProjection",
    "ExecutionLinkNoteProjection",
    "ExecutionLinkProjection",
    "MongoAgentExecutionLinkRepository",
]
