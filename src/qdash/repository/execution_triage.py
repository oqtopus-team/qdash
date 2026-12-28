"""Read-only Agent diagnoses of executions, as one document per diagnosis.

Every write is one insert or one conditional update of one document. A diagnosis is started
by inserting it with its scope key in ``active_key``; the unique partial index over that key
refuses a second active diagnosis of the same scope. Settling a diagnosis clears the key, so
the scope can be diagnosed again while the settled record stays as history.

Reads of one execution's diagnoses return :class:`ExecutionTriageModel`, projected without the
evidence bundle (``triage_context`` and ``tool_trace``), which only ``find`` reads. A page of the
project's diagnoses returns :class:`ExecutionTriageListItemModel`, without the structured report
too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.execution_triage import (
    ACTIVE_EXECUTION_TRIAGE_STATUSES,
    ExecutionTriageListItemModel,
    ExecutionTriageModel,
)
from qdash.datamodel.run_triage import RunTriageStatus
from qdash.dbmodel.execution.execution_triage import ExecutionTriageDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import timedelta

# The stored diagnosis this repository returns and accepts. Services name it through this
# alias so they depend on the repository's contract, not on the persistence model.
ExecutionTriageRecord: TypeAlias = ExecutionTriageDocument

ERROR_LIMIT = 2_000
_ACTIVE = [status.value for status in ACTIVE_EXECUTION_TRIAGE_STATUSES]


@dataclass(frozen=True)
class ExecutionTriagePage:
    """One page of diagnoses, newest first, and how many match in total."""

    items: list[ExecutionTriageListItemModel]
    total: int


class MongoExecutionTriageRepository:
    """Store and read execution diagnoses."""

    def insert(self, doc: ExecutionTriageDocument) -> None:
        """Insert a settled diagnosis, which holds no scope."""
        doc.insert()

    def start(self, doc: ExecutionTriageDocument) -> bool:
        """Insert a diagnosis; False when an active one of its scope already exists."""
        try:
            doc.insert()
        except DuplicateKeyError:
            return False
        return True

    def find(self, project_id: str, evaluation_id: str) -> ExecutionTriageDocument | None:
        return ExecutionTriageDocument.find_one(
            {"project_id": project_id, "evaluation_id": evaluation_id}
        ).run()

    def find_active(self, project_id: str, active_key: str) -> ExecutionTriageDocument | None:
        return ExecutionTriageDocument.find_one(
            {"project_id": project_id, "active_key": active_key}
        ).run()

    def transition(self, evaluation_id: str, expected: RunTriageStatus, **fields: Any) -> bool:
        """Write fields only while the diagnosis is still active in ``expected``."""
        values = {
            name: value.value if isinstance(value, RunTriageStatus) else value
            for name, value in fields.items()
        }
        if values.get("status") not in (None, *_ACTIVE):
            values["active_key"] = None
        result = ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": evaluation_id, "status": expected.value}, {"$set": values}
        )
        return int(result.matched_count) == 1

    def fail(self, evaluation_id: str, error: str, duration_ms: int | None = None) -> None:
        """Record an active diagnosis ``failed`` and release its scope.

        ``duration_ms`` is how long its Agent turn ran before it failed, when one started.
        """
        values = _failed(error[:ERROR_LIMIT])
        if duration_ms is not None:
            values["duration_ms"] = duration_ms
        ExecutionTriageDocument.get_collection().update_one(
            {"evaluation_id": evaluation_id, "status": {"$in": _ACTIVE}}, {"$set": values}
        )

    def fail_stale(self, project_id: str, execution_id: str | None, stale_after: timedelta) -> int:
        """Record ``failed`` for diagnoses active longer than ``stale_after``.

        Scoped to the project, and to one execution when ``execution_id`` is given. The
        process running such a diagnosis stopped; without this its scope stays held and its
        readers keep polling it.
        """
        query: dict[str, Any] = {
            "project_id": project_id,
            "status": {"$in": _ACTIVE},
            "requested_at": {"$lt": now() - stale_after},
        }
        if execution_id is not None:
            query["execution_id"] = execution_id
        result = ExecutionTriageDocument.get_collection().update_many(
            query,
            {"$set": _failed("The diagnosis did not finish; the API process running it stopped")},
        )
        return int(result.modified_count)

    def latest_whole(self, project_id: str, execution_id: str) -> ExecutionTriageModel | None:
        """The newest diagnosis of the whole execution, however many scoped ones are newer."""
        docs = (
            ExecutionTriageDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                    "qid": None,
                    "task_id": None,
                }
            )
            .sort(_NEWEST_FIRST)
            .limit(1)
            .project(ExecutionTriageModel)
            .run()
        )
        return docs[0] if docs else None

    def list_for_execution(
        self, project_id: str, execution_id: str, *, limit: int
    ) -> list[ExecutionTriageModel]:
        return (
            ExecutionTriageDocument.find({"project_id": project_id, "execution_id": execution_id})
            .sort(_NEWEST_FIRST)
            .limit(limit)
            .project(ExecutionTriageModel)
            .run()
        )

    def list_page(
        self,
        project_id: str,
        *,
        chip_id: str | None = None,
        execution_id: str | None = None,
        statuses: Iterable[RunTriageStatus] | None = None,
        skip: int = 0,
        limit: int = 20,
    ) -> ExecutionTriagePage:
        query: dict[str, Any] = {"project_id": project_id}
        if chip_id is not None:
            query["chip_id"] = chip_id
        if execution_id is not None:
            query["execution_id"] = execution_id
        if statuses is not None:
            query["status"] = {"$in": [status.value for status in statuses]}
        items = (
            ExecutionTriageDocument.find(query)
            .sort(_NEWEST_FIRST)
            .skip(skip)
            .limit(limit)
            .project(ExecutionTriageListItemModel)
            .run()
        )
        total = ExecutionTriageDocument.find(query).count()
        return ExecutionTriagePage(items=items, total=total)


# Diagnoses requested at the same instant are ordered by ID, so pages never repeat one.
_NEWEST_FIRST = [
    ("requested_at", SortDirection.DESCENDING),
    ("evaluation_id", SortDirection.DESCENDING),
]


def _failed(error: str) -> dict[str, Any]:
    return {
        "status": RunTriageStatus.FAILED.value,
        "error": error,
        "completed_at": now(),
        "active_key": None,
    }


__all__ = ["ExecutionTriagePage", "ExecutionTriageRecord", "MongoExecutionTriageRepository"]
