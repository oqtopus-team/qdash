"""MongoDB implementation of ExecutionHistoryRepository.

This module provides the concrete MongoDB implementation for execution
history persistence operations.
"""

import logging
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Annotated, Any, ClassVar, TypeAlias, TypedDict

from pydantic import BaseModel, Field

from qdash.datamodel.field_types import ElapsedSeconds, TimezoneAwareDatetime
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection

logger = logging.getLogger(__name__)

# Smallest cursor batch for streaming list heads past excluded executions.
_MIN_HEAD_BATCH = 100

# The stored execution this repository returns. Services name it through this alias so they
# depend on the repository's contract, not on the persistence model.
ExecutionHistoryRecord: TypeAlias = ExecutionHistoryDocument


class ExecutionHeadRow(TypedDict, total=False):
    """An execution's ID and start, as stored, for ordering rows of a list."""

    execution_id: str
    start_at: datetime | None


class ExecutionStartRow(BaseModel):
    """Projection of an execution to the fields the activity chart counts."""

    start_at: datetime | None = None
    status: str


class ExecutionHourCountRow(BaseModel):
    """Executions of one status started in one local hour, as the activity chart counts them."""

    year: int
    day_of_year: int
    hour: int
    status: str
    count: int


# The note keys a list row keeps. A note can hold megabytes of stage results, which only
# the execution detail shows; a list reads the IDs that relate a row and the step kind.
LIST_NOTE_KEYS: tuple[str, ...] = ("flow_run_id", "calibration_run_id", "step_kind")


class ExecutionListRow(BaseModel):
    """Projection of an execution to what a list row shows and relates it through.

    ``note`` holds only the ``LIST_NOTE_KEYS`` the stored note has. A row is read-only: it is
    not a document and cannot be saved over the full one.
    """

    project_id: str | None = None
    execution_id: str
    name: str
    status: str
    message: str
    user_id: str | None = None
    username: str
    chip_id: str
    tags: list[str] = Field(default_factory=list)
    note: Annotated[dict[str, Any], Field(default_factory=dict)]
    start_at: TimezoneAwareDatetime = None
    end_at: TimezoneAwareDatetime = None
    elapsed_time: ElapsedSeconds = None

    class Settings:
        """Read only the row's fields and the small note keys."""

        projection: ClassVar[dict[str, int]] = {
            "_id": 0,
            "project_id": 1,
            "execution_id": 1,
            "name": 1,
            "status": 1,
            "message": 1,
            "user_id": 1,
            "username": 1,
            "chip_id": 1,
            "tags": 1,
            "start_at": 1,
            "end_at": 1,
            "elapsed_time": 1,
            **{f"note.{key}": 1 for key in LIST_NOTE_KEYS},
        }


class MongoExecutionHistoryRepository:
    """MongoDB implementation of ExecutionHistoryRepository.

    This class encapsulates all MongoDB-specific logic for execution history
    data access.

    Example
    -------
        >>> repo = MongoExecutionHistoryRepository()
        >>> executions = repo.list_by_chip(
        ...     project_id="proj-1",
        ...     chip_id="64Qv3",
        ...     skip=0,
        ...     limit=20,
        ... )

    """

    @staticmethod
    def _chip_query(
        project_id: str,
        chip_id: str,
        started_between: tuple[datetime, datetime] | None,
    ) -> dict[str, Any]:
        """Filter for a chip's executions, optionally those started in ``[start, end)``."""
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}
        if started_between is not None:
            start, end = started_between
            query["start_at"] = {"$gte": start, "$lt": end}
        return query

    def list_by_chip(
        self,
        *,
        project_id: str,
        chip_id: str,
        skip: int = 0,
        limit: int = 20,
        started_between: tuple[datetime, datetime] | None = None,
    ) -> list[ExecutionListRow]:
        """List a chip's executions, newest first, with pagination.

        ``started_between`` restricts the list to executions whose start time falls in
        the half-open window ``[start, end)``; executions without a start time are
        excluded by it. Rows carry only the list fields; read one execution with
        ``find_by_id`` for its full note.
        """
        return (
            ExecutionHistoryDocument.find(
                self._chip_query(project_id, chip_id, started_between),
                sort=[("start_at", SortDirection.DESCENDING)],
            )
            .skip(skip)
            .limit(limit)
            .project(ExecutionListRow)
            .run()
        )

    def count_by_chip(
        self,
        *,
        project_id: str,
        chip_id: str,
        started_between: tuple[datetime, datetime] | None = None,
        excluding: Sequence[str] | None = None,
    ) -> int:
        """Count a chip's executions, with the same optional window as ``list_by_chip``.

        ``excluding`` leaves out the executions with those IDs.
        """
        query = self._chip_query(project_id, chip_id, started_between)
        if excluding is not None:
            query["execution_id"] = {"$nin": list(excluding)}
        return ExecutionHistoryDocument.find(query).count()

    def list_heads_by_chip(
        self,
        *,
        project_id: str,
        chip_id: str,
        started_between: tuple[datetime, datetime] | None,
        excluding: Collection[str],
        limit: int,
    ) -> list[ExecutionHeadRow]:
        """The ID and start of a chip's newest executions, except those in ``excluding``.

        Newest first; executions started at the same instant are ordered by ID, so the
        order is stable across reads. Only the two fields are read. The excluded IDs are
        skipped while the cursor streams in index order instead of being sent as a ``$nin``,
        so the query stays small however many executions are excluded and stops reading
        once ``limit`` rows are found.
        """
        if limit <= 0:
            return []
        skipped = excluding if isinstance(excluding, (set, frozenset)) else frozenset(excluding)
        cursor = (
            ExecutionHistoryDocument.get_collection()
            .find(
                self._chip_query(project_id, chip_id, started_between),
                {"_id": 0, "execution_id": 1, "start_at": 1},
            )
            .sort(
                [("start_at", SortDirection.DESCENDING), ("execution_id", SortDirection.DESCENDING)]
            )
            # At most ``limit`` rows past the excluded ones are ever needed.
            .limit(limit + len(skipped))
            .batch_size(max(limit, _MIN_HEAD_BATCH))
        )
        heads: list[ExecutionHeadRow] = []
        try:
            for row in cursor:
                if row.get("execution_id") in skipped:
                    continue
                heads.append(ExecutionHeadRow(**row))
                if len(heads) >= limit:
                    break
        finally:
            cursor.close()
        return heads

    def count_started_by_local_hour(
        self,
        *,
        project_id: str,
        chip_id: str | None,
        since: datetime,
        timezone: str,
    ) -> list[ExecutionHourCountRow]:
        """Count executions started at or after ``since`` per local hour of ``timezone`` and status.

        Counts one chip's executions, or every chip's in the project when ``chip_id`` is
        ``None``. MongoDB groups the executions by the
        calendar date and hour their start falls on in ``timezone`` (an IANA name), so only
        one row per hour and status is returned however many executions there are. Hours
        without executions have no row.
        """
        query: dict[str, Any] = {"project_id": project_id, "start_at": {"$gte": since}}
        if chip_id is not None:
            query["chip_id"] = chip_id
        local = {"date": "$start_at", "timezone": timezone}
        pipeline: list[dict[str, Any]] = [
            {"$match": query},
            {
                "$group": {
                    "_id": {
                        "year": {"$year": local},
                        "day_of_year": {"$dayOfYear": local},
                        "hour": {"$hour": local},
                        "status": "$status",
                    },
                    "count": {"$sum": 1},
                }
            },
        ]
        rows: list[ExecutionHourCountRow] = []
        for doc in ExecutionHistoryDocument.get_collection().aggregate(pipeline):
            key = doc["_id"]
            status = key.get("status")
            rows.append(
                ExecutionHourCountRow(
                    year=int(key["year"]),
                    day_of_year=int(key["day_of_year"]),
                    hour=int(key["hour"]),
                    status=status if isinstance(status, str) else "",
                    count=int(doc["count"]),
                )
            )
        return rows

    def find_latest_by_project(self, project_id: str) -> ExecutionHistoryDocument | None:
        """Find the most recently started execution for a project."""
        results = (
            ExecutionHistoryDocument.find(
                {"project_id": project_id},
                sort=[("start_at", SortDirection.DESCENDING)],
            )
            .limit(1)
            .run()
        )
        return results[0] if results else None

    def find_by_id(
        self,
        project_id: str,
        execution_id: str,
    ) -> ExecutionHistoryDocument | None:
        """Find an execution by ID.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier

        Returns
        -------
        ExecutionHistoryDocument | None
            The execution document if found, None otherwise

        """
        return ExecutionHistoryDocument.find_one(
            {"project_id": project_id, "execution_id": execution_id}
        ).run()

    def find_on_chip(
        self, project_id: str, chip_id: str, execution_id: str
    ) -> ExecutionHistoryDocument | None:
        """The project's execution with this ID, only when it ran on ``chip_id``."""
        return ExecutionHistoryDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "execution_id": execution_id}
        ).run()

    def list_by_flow_run_id(
        self,
        project_id: str,
        flow_run_id: str,
    ) -> list[ExecutionHistoryDocument]:
        """Every execution of one Prefect flow run, oldest first.

        A pipeline run creates one execution per step it reaches; they share
        ``note.flow_run_id``.
        """
        return (
            ExecutionHistoryDocument.find(
                {"project_id": project_id, "note.flow_run_id": flow_run_id}
            )
            .sort([("start_at", SortDirection.ASCENDING)])
            .run()
        )

    def find_by_flow_run_id(
        self,
        project_id: str,
        flow_run_id: str,
    ) -> ExecutionHistoryDocument | None:
        """Find the QDash execution created by a Prefect flow run."""
        return ExecutionHistoryDocument.find_one(
            {"project_id": project_id, "note.flow_run_id": flow_run_id}
        ).run()

    def list_project_ids_by_flow_run_id(self, flow_run_id: str) -> set[str]:
        """The non-empty project IDs of every execution recorded for a Prefect flow run.

        Searches across projects, for callers that know the flow run but not its project.
        """
        executions = ExecutionHistoryDocument.find({"note.flow_run_id": flow_run_id}).run()
        return {
            execution.project_id
            for execution in executions
            if execution.project_id is not None and execution.project_id != ""
        }

    def list_with_status(
        self,
        *,
        project_id: str,
        statuses: Sequence[str],
        execution_id: str | None = None,
    ) -> list[ExecutionHistoryDocument]:
        """List a project's executions in one of ``statuses``, optionally only one ID."""
        query: dict[str, Any] = {"project_id": project_id, "status": {"$in": list(statuses)}}
        if execution_id is not None:
            query["execution_id"] = execution_id
        return ExecutionHistoryDocument.find(query).run()

    def list_with_status_in_projects(
        self,
        *,
        project_ids: Sequence[str],
        statuses: Sequence[str],
    ) -> list[ExecutionHistoryDocument]:
        """List the executions in one of ``statuses`` across several projects at once."""
        return ExecutionHistoryDocument.find(
            {"project_id": {"$in": list(project_ids)}, "status": {"$in": list(statuses)}}
        ).run()

    def list_by_ids(
        self,
        *,
        project_id: str,
        execution_ids: Sequence[str],
    ) -> list[ExecutionHistoryDocument]:
        """List a project's executions with the given IDs, in one query."""
        return ExecutionHistoryDocument.find(
            {"project_id": project_id, "execution_id": {"$in": list(execution_ids)}}
        ).run()

    def list_rows_by_ids(
        self,
        *,
        project_id: str,
        execution_ids: Sequence[str],
    ) -> list[ExecutionListRow]:
        """A project's executions with the given IDs as list rows, in one query."""
        return (
            ExecutionHistoryDocument.find(
                {"project_id": project_id, "execution_id": {"$in": list(execution_ids)}}
            )
            .project(ExecutionListRow)
            .run()
        )

    def find(
        self,
        query: dict[str, Any],
        sort: list[tuple[str, SortDirection]] | None = None,
    ) -> list[ExecutionHistoryDocument]:
        """The executions matching a query built by a service, such as a run's step scope.

        ``sort`` orders them; without it they come in the collection's natural order.
        """
        finder = ExecutionHistoryDocument.find(query)
        if sort is not None and len(sort) > 0:
            finder = finder.sort(sort)
        return finder.run()
