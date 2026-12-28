"""MongoDB implementation of ExecutionCounterRepository.

This module provides the concrete MongoDB implementation for execution
counter operations.
"""

import logging
from datetime import datetime

from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.project_execution_counter import ProjectExecutionCounterDocument
from qdash.dbmodel.lookups import user_id_for_username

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
        """Get the next execution index atomically.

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

        result: int = ProjectExecutionCounterDocument.get_next_index(
            date=date,
            username=username,
            user_id=self._user_id_for_username(username),
            chip_id=chip_id,
            project_id=project_id,
        )
        return result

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
