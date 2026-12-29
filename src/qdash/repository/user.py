"""MongoDB implementation of UserRepository.

This module provides the concrete MongoDB implementation for user
data access operations.
"""

import logging
from collections.abc import Sequence
from typing import Any, TypeAlias, TypedDict
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.lookups import invalidate_user_lookup, user_id_for_username

logger = logging.getLogger(__name__)

# The stored user account this repository returns and accepts. Services name it through this
# alias so they depend on the repository's contract, not on the persistence model.
UserRecord: TypeAlias = UserDocument


class UserProfileRow(TypedDict, total=False):
    """The public profile fields of a user, as read by ``find_profiles``.

    A field the stored user lacks is absent from the row.
    """

    username: str
    display_name: str | None
    organization: str | None
    avatar_key: str | None


class MongoUserRepository:
    """MongoDB implementation of UserRepository.

    This class delegates to UserDocument for user data access.

    Example
    -------
        >>> repo = MongoUserRepository()
        >>> project_id = repo.get_default_project_id(username="alice")

    """

    def find_one(self, query: dict[str, Any]) -> UserDocument | None:
        """Find a single user document by query.

        Parameters
        ----------
        query : dict[str, Any]
            MongoDB query dict

        Returns
        -------
        UserDocument | None
            The user document if found, None otherwise

        """
        return UserDocument.find_one(query).run()

    def link_cloudflare_identity(self, user_id: str, identity: str) -> bool:
        """Atomic, idempotent assignment. The partial unique index prevents double claims.

        False when the user is unknown, disabled, must change a temporary password, or has a
        different link, or when another user holds the identity.
        """
        try:
            result = UserDocument.get_collection().update_one(
                {
                    "user_id": user_id,
                    "disabled": {"$ne": True},
                    "must_change_password": {"$ne": True},
                    "cloudflare_access_identity": {"$in": [None, identity]},
                },
                {"$set": {"cloudflare_access_identity": identity}},
            )
        except DuplicateKeyError:
            return False
        return bool(result.matched_count)

    def unlink_cloudflare_identity(self, user_id: str) -> None:
        UserDocument.get_collection().update_one(
            {"user_id": user_id}, {"$unset": {"cloudflare_access_identity": ""}}
        )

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
        user = self.find_one({"username": username})
        if user is None:
            return None
        # default_project_id is str | None
        default_project_id: str | None = user.default_project_id
        return default_project_id

    def find_by_username(self, username: str) -> UserDocument | None:
        """Find a user by username.

        Parameters
        ----------
        username : str
            The username to look up

        Returns
        -------
        UserDocument | None
            The user document if found, None otherwise

        """
        return self.find_one({"username": username})

    def insert(self, user: UserDocument) -> None:
        """Insert a new user document.

        Parameters
        ----------
        user : UserDocument
            The user document to insert

        """
        user.insert()
        invalidate_user_lookup(user.username)

    def insert_if_absent(self, user: UserDocument) -> bool:
        """Insert a new user document unless a user with its username exists.

        Returns False, leaving the stored user as it is, when another process inserted the
        user first.

        Raises
        ------
        DuplicateKeyError
            If another unique value, the user ID or the access token, is already taken.

        """
        try:
            self.insert(user)
        except DuplicateKeyError as exc:
            if not self._is_username_clash(exc, user.username):
                raise
            return False
        return True

    def _is_username_clash(self, exc: DuplicateKeyError, username: str) -> bool:
        """Whether the write broke the unique username index, not another unique key.

        MongoDB names the violated index keys in ``keyPattern``; when a server or test double
        leaves it out, the stored user decides.
        """
        key_pattern = (exc.details or {}).get("keyPattern")
        if isinstance(key_pattern, dict):
            return "username" in key_pattern
        return self.find_by_username(username) is not None

    def save(self, user: UserDocument) -> None:
        """Save (update) an existing user document, except its Cloudflare identity link.

        Parameters
        ----------
        user : UserDocument
            The user document to save

        """
        user.save()
        invalidate_user_lookup(user.username)

    def user_id_for_username(self, username: str | None) -> str | None:
        """Return the user ID for ``username``, or None when it is empty or unknown."""
        return user_id_for_username(username)

    def count(self) -> int:
        """Count every user account."""
        return UserDocument.find_all().count()

    def list_page(self, *, skip: int, limit: int) -> list[UserDocument]:
        """List user accounts in storage order, one page at a time."""
        return list(UserDocument.find_all().skip(skip).limit(limit).run())

    def find(self, query: dict[str, Any]) -> list[UserDocument]:
        """Find user documents by query."""
        return list(UserDocument.find(query).run())

    def count_with_role(self, role: SystemRole) -> int:
        """Count the users holding a system role."""
        return UserDocument.find({"system_role": role}).count()

    def find_profiles(self, usernames: Sequence[str]) -> dict[str, UserProfileRow]:
        """Read the profile fields of each named user in one query, keyed by username."""
        if not usernames:
            return {}
        rows = UserDocument.get_collection().find(
            {"username": {"$in": list(usernames)}},
            {"_id": 0, "username": 1, "display_name": 1, "organization": 1, "avatar_key": 1},
        )
        return {row["username"]: UserProfileRow(**row) for row in rows}

    def set_default_project(
        self, user_id: str, project_id: str, *, only_if_unset: bool = False
    ) -> str | None:
        """Write only the user's default project and update time, and return a write token.

        Returns None when no user matched. Other fields are left untouched, so a concurrent
        change such as an administrator revoking ``can_create_projects`` is never
        overwritten. With ``only_if_unset`` the write applies only while the user has no
        default project, and returns None when a default is already set.

        The token, stored as ``default_project_token`` outside the model, identifies this
        write for ``clear_default_project_for_user``; unlike a time, no two writes share it.
        """
        query: dict[str, Any] = {"user_id": user_id}
        if only_if_unset:
            query["default_project_id"] = {"$in": [None, ""]}
        token = uuid4().hex
        result = UserDocument.get_collection().update_one(
            query,
            {
                "$set": {
                    "default_project_id": project_id,
                    "default_project_token": token,
                    "system_info.updated_at": now(),
                }
            },
        )
        return token if result.matched_count > 0 else None

    def clear_default_project(self, project_id: str) -> None:
        """Unset the default project of every user whose default is ``project_id``."""
        UserDocument.find({"default_project_id": project_id}).update_many(
            {"$set": {"default_project_id": None}}
        ).run()

    def clear_default_project_for_user(
        self, user_id: str, project_id: str, *, expected_token: str | None = None
    ) -> bool:
        """Unset one user's default project if it is still ``project_id``; whether it was.

        The comparison and the write are one update, so a default the user switched to
        another project in the meantime is kept. With ``expected_token``, the token
        ``set_default_project`` returned, only that write is undone: a later one, even of
        the same project, is kept.
        """
        query: dict[str, Any] = {"user_id": user_id, "default_project_id": project_id}
        if expected_token is not None:
            query["default_project_token"] = expected_token
        result = UserDocument.get_collection().update_one(
            query,
            {
                "$set": {"default_project_id": None, "system_info.updated_at": now()},
                "$unset": {"default_project_token": ""},
            },
        )
        return result.modified_count > 0

    def delete(self, user: UserDocument) -> None:
        """Delete a user document."""
        user.delete()
        invalidate_user_lookup(user.username)
