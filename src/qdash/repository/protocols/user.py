"""User repository protocol."""

from typing import Protocol, runtime_checkable


@runtime_checkable
class UserRepository(Protocol):
    """Protocol for user data access.

    This repository provides read access to user information.
    Used primarily for resolving default project IDs.

    """

    def get_default_project_id(self, username: str) -> str | None:
        """Get the user's default project ID.

        Parameters
        ----------
        username : str
            The username to look up

        Returns
        -------
        str | None
            The default project ID, or None if not set or user not found

        """
        ...
