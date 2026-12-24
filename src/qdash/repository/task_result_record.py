"""MongoDB reads and edits of stored task results for the API.

``MongoTaskResultHistoryRepository`` owns writes from the workflow and the metric
aggregations; this module holds what only the API needs: the investigation list, the
latest-in-window lookup, re-execution links, the metrics exclusion flag, and the records
a manual parameter edit stores.
"""

from datetime import datetime
from typing import Any

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.task_result_history import TaskResultHistoryRecord, TaskResultListRow


class MongoTaskResultRecordRepository:
    """Lists, looks up, stores and flags task results for the API."""

    def insert(self, record: TaskResultHistoryRecord) -> None:
        """Store a new task result built by the API, such as a manual parameter edit."""
        record.insert()

    def save(self, record: TaskResultHistoryRecord) -> None:
        """Write back a task result loaded or inserted through this repository."""
        record.save()

    def find_by_name_and_status(
        self, *, project_id: str, task_id: str, name: str, status: str
    ) -> TaskResultHistoryRecord | None:
        """The result ``task_id`` when it ran task ``name`` and ended with ``status``."""
        return TaskResultHistoryDocument.find_one(
            {"project_id": project_id, "task_id": task_id, "name": name, "status": status}
        ).run()

    def list_rows(self, query: dict[str, Any], *, skip: int, limit: int) -> list[TaskResultListRow]:
        """One page of matching results, newest start first, read as list rows.

        ``task_id`` breaks ``start_at`` ties so pages never overlap; the sort matches the
        ``(project_id[, chip_id], start_at, task_id)`` indexes, so MongoDB walks one and
        stops at the limit instead of sorting every match in memory.
        """
        return (
            TaskResultHistoryDocument.find(query)
            .sort([("start_at", SortDirection.DESCENDING), ("task_id", SortDirection.ASCENDING)])
            .skip(skip)
            .limit(limit)
            .project(TaskResultListRow)
            .run()
        )

    def count_by_status(self, query: dict[str, Any]) -> dict[str | None, int]:
        """How many results match ``query``, keyed by their stored ``status``."""
        rows = TaskResultHistoryDocument.aggregate(
            [
                {"$match": query},
                {"$group": {"_id": "$status", "count": {"$sum": 1}}},
            ]
        ).run()
        return {row.get("_id"): int(row.get("count") or 0) for row in rows}

    def list_re_executions(self, *, project_id: str, task_id: str) -> list[TaskResultHistoryRecord]:
        """The results re-executed from the task result ``task_id``."""
        return list(
            TaskResultHistoryDocument.find(
                {"project_id": project_id, "source_task_id": task_id}
            ).run()
        )

    def find_latest_in_window(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        qids: list[str],
        start_time: datetime,
        end_time: datetime,
    ) -> list[TaskResultHistoryRecord]:
        """The latest result per qid of ``task`` that started in ``[start_time, end_time)``.

        Collapses to one row per qid inside MongoDB, like
        ``MongoTaskResultHistoryRepository.find_latest_by_chip_and_qids``, so a busy day does
        not ship every repetition of the task to the API only to drop all but the newest.
        """
        pipeline: list[dict[str, Any]] = [
            {
                "$match": {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "name": task,
                    "qid": {"$in": qids},
                    "start_at": {"$gte": start_time, "$lt": end_time},
                }
            },
            # task_id breaks end_at ties so the same row wins on every request.
            {"$sort": {"qid": 1, "end_at": -1, "task_id": 1}},
            {"$group": {"_id": "$qid", "doc": {"$first": "$$ROOT"}}},
            {"$replaceRoot": {"newRoot": "$doc"}},
            # Coerce legacy null values so historical dirty rows still parse.
            {
                "$set": {
                    "upstream_id": {"$ifNull": ["$upstream_id", ""]},
                    "message": {"$ifNull": ["$message", ""]},
                    "warnings": {"$ifNull": ["$warnings", []]},
                }
            },
        ]
        return list(
            TaskResultHistoryDocument.aggregate(
                pipeline, projection_model=TaskResultHistoryDocument
            ).run()
        )

    def set_excluded(
        self,
        *,
        project_id: str,
        task_id: str,
        excluded: bool,
        reason: str,
        user_id: str,
        username: str,
    ) -> TaskResultHistoryRecord | None:
        """Record whether a result is excluded from metrics; None when it does not exist.

        The reason is kept only while the result is excluded.
        """
        doc = TaskResultHistoryDocument.find_one(
            {"project_id": project_id, "task_id": task_id}
        ).run()
        if doc is None:
            return None
        doc.excluded = excluded
        doc.excluded_reason = reason if excluded else ""
        doc.excluded_by_user_id = user_id
        doc.excluded_by = username
        doc.excluded_at = now()
        doc.save()
        return doc
