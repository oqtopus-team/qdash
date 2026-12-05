"""Task definition repository protocol."""

from typing import Protocol, runtime_checkable


@runtime_checkable
class TaskRepository(Protocol):
    """Protocol for task definition access.

    This repository provides read access to task definitions used for
    validating task names before execution.

    Example
    -------
        >>> repo = MongoTaskRepository()
        >>> names = repo.get_task_names(username="alice")
        >>> if "CheckFreq" in names:
        ...     print("Task is valid")

    """

    def get_task_names(self, username: str) -> list[str]:
        """Get all task names available for a user.

        Parameters
        ----------
        username : str
            The username to look up tasks for

        Returns
        -------
        list[str]
            List of available task names

        """
        ...
