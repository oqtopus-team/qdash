"""MongoDB implementation of ExecutionCounterRepository.

This module provides the concrete MongoDB implementation for execution
counter operations.
"""

import logging
import re
from contextlib import suppress
from datetime import datetime

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.project_execution_counter import ProjectExecutionCounterDocument
from qdash.repository.lookups import user_id_for_username

logger = logging.getLogger(__name__)


def _is_calendar_date(value: str) -> bool:
    """Whether eight digits name a real day; imported history may hold others."""
    try:
        datetime.strptime(value, "%Y%m%d")  # noqa: DTZ007 - only checks the date.
    except ValueError:
        return False
    return True


class MongoExecutionCounterRepository:
    """MongoDB implementation of ExecutionCounterRepository.

    This class provides atomic counter generation for execution IDs,
    scoped by date and project_id across all chips. Username records the latest actor.

    Example
    -------
        >>> repo = MongoExecutionCounterRepository()
        >>> index = repo.get_next_index(
        ...     date="20240115",
        ...     username="alice",
        ...     chip_id="64Qv3",
        ...     project_id="proj-1"
        ... )
        >>> print(index)  # 0, 1, 2, ...

    """

    _user_id_for_username = staticmethod(user_id_for_username)

    def get_next_index(
        self,
        date: str,
        username: str,
        chip_id: str,
        project_id: str | None,
    ) -> int:
        """Atomically increment a shared counter, starting above the IDs in stored history.

        Upgrade all ID producers together: old workers still allocate chip-local IDs.
        Existing history is left untouched, including previously colliding IDs.

        Parameters
        ----------
        date : str
            The date string (e.g., "20240115")
        username : str
            The username
        chip_id : str
            The chip identifier
        project_id : str | None
            The project identifier

        Returns
        -------
        int
            The next index (0 on first call, then 1, 2, 3...)

        """
        if project_id is None:
            msg = "project_id is required to generate an execution index"
            raise ValueError(msg)

        user_id = self._user_id_for_username(username)
        collection = ProjectExecutionCounterDocument.get_collection()
        key = {"project_id": project_id, "date": date}
        if collection.find_one(key, {"_id": 1}) is None:
            initial_index = -1
            pattern = rf"^{re.escape(date)}-([0-9]+)$"
            for name in ("execution_history", "task_result_history"):
                for record in collection.database[name].find(
                    {"project_id": project_id, "execution_id": {"$regex": pattern}},
                    {"execution_id": 1},
                ):
                    initial_index = max(
                        initial_index, int(record["execution_id"].rsplit("-", 1)[1])
                    )
            # Another producer may initialize the same project/date counter.
            with suppress(DuplicateKeyError):
                collection.update_one(
                    key,
                    {"$setOnInsert": {**key, "index": initial_index, "chip_ids": []}},
                    upsert=True,
                )

        result = collection.find_one_and_update(
            key,
            {
                "$inc": {"index": 1},
                "$set": {"username": username, "user_id": user_id},
                "$addToSet": {"chip_ids": chip_id},
            },
            return_document=ReturnDocument.AFTER,
        )
        if result is None:
            raise RuntimeError("Project execution counter disappeared during allocation")
        return int(result["index"])

    def get_dates_for_chip(
        self,
        project_id: str,
        chip_id: str,
    ) -> list[str]:
        """Get all dates with execution records for a chip.

        Executions recorded before the project-wide counter existed are found by the date
        their ID starts with.

        Parameters
        ----------
        project_id : str | None
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        list[str]
            List of date strings (e.g., ["20240115", "20240116"])

        """
        history_dates = ExecutionHistoryDocument.aggregate(
            [
                {
                    "$match": {
                        "project_id": project_id,
                        "chip_id": chip_id,
                        "execution_id": {"$regex": "^[0-9]{8}-[0-9]+$"},
                    }
                },
                {"$group": {"_id": {"$substr": ["$execution_id", 0, 8]}}},
            ]
        ).run()
        shared_counters = ProjectExecutionCounterDocument.find(
            {"project_id": project_id, "chip_ids": chip_id}
        ).run()
        return sorted(
            {row["_id"] for row in history_dates if _is_calendar_date(row["_id"])}
            | {counter.date for counter in shared_counters}
        )
