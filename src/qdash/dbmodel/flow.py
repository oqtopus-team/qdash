"""Database model for project-defined flows."""

from datetime import datetime
from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import Document, SortDirection


class FlowDocument(Document):
    """Project-defined Flow metadata.

    Attributes
    ----------
        name (str): Flow name (filename without .py extension).
        username (str): Creator username.
        chip_id (str): Target chip ID.
        description (str): Flow description.
        flow_function_name (str): Entry point function name in the Python file.
        default_parameters (dict): Default parameters for flow execution.
        file_path (str): Display path of the flow, ``<project_id>/<name>.py``.
        code (str): Python source of the flow; the worker runs this text.
        created_at (datetime): Timestamp when flow was created.
        updated_at (datetime): Timestamp when flow was last updated.
        tags (list[str]): Tags for categorization and search.
        folder (str): Slash-separated folder path inside the creator's space; "" is the root.
        is_archived (bool): Whether the flow is archived (read-only, hidden by default).
        archived_at (datetime | None): Timestamp when the flow was archived.
        backend (str | None): Backend whose work pool runs the flow; None uses the
            deployment default backend.

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    name: Annotated[str, Field(description="Flow name (filename without .py)")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    chip_id: Annotated[str, Field(description="Target chip ID")]
    description: Annotated[str, Field(default="", description="Flow description")]
    flow_function_name: Annotated[str, Field(description="Entry point function name")]
    default_parameters: Annotated[
        dict[str, Any], Field(default_factory=dict, description="Default parameters for execution")
    ]
    default_run_parameters: Annotated[
        dict[str, Any],
        Field(
            default_factory=dict,
            description="Default run parameters applied to all tasks (e.g., interval, shots)",
        ),
    ]
    file_path: Annotated[
        str, Field(description="Display path of the flow (<project_id>/<name>.py)")
    ]
    code: Annotated[str, Field(default="", description="Python source code of the saved flow")]
    deployment_id: Annotated[str | None, Field(default=None, description="Prefect deployment ID")]
    created_at: Annotated[datetime, Field(default_factory=now, description="Creation timestamp")]
    updated_at: Annotated[datetime, Field(default_factory=now, description="Last update timestamp")]
    tags: Annotated[list[str], Field(default_factory=list, description="Tags for categorization")]
    folder: Annotated[
        str,
        Field(
            default="",
            description="Slash-separated folder path inside the creator's space (empty = root)",
        ),
    ]
    is_archived: Annotated[bool, Field(default=False, description="Whether this flow is archived")]
    archived_at: Annotated[
        datetime | None, Field(default=None, description="Timestamp when flow was archived")
    ]
    backend: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Target backend name whose work pool runs this flow; null uses the "
                "deployment default backend"
            ),
        ),
    ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "flows"
        indexes: ClassVar = [
            [
                ("project_id", ASCENDING),
                ("username", ASCENDING),
                ("name", ASCENDING),
            ],  # Legacy lookup by project+user+name
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("name", ASCENDING),
                ],
                unique=True,
            ),  # Unique project-scoped flow name
            [
                ("project_id", ASCENDING),
                ("username", ASCENDING),
                ("created_at", DESCENDING),
            ],  # List by project+user, sorted by creation date
            [
                ("project_id", ASCENDING),
                ("user_id", ASCENDING),
                ("created_at", DESCENDING),
            ],  # List by project+user_id, sorted by creation date
            [
                ("project_id", ASCENDING),
                ("updated_at", DESCENDING),
            ],  # List by project, sorted by update date
            [("project_id", ASCENDING), ("chip_id", ASCENDING)],  # Lookup by project+chip
        ]

    @classmethod
    def find_by_project_and_name(cls, project_id: str, name: str) -> "FlowDocument | None":
        """Find flow by project and name.

        Args:
        ----
            project_id: Project identifier
            name: Flow name

        Returns:
        -------
            FlowDocument if found, None otherwise

        """
        return cls.find_one({"project_id": project_id, "name": name}).run()

    @classmethod
    def list_by_project(
        cls, project_id: str, *, include_archived: bool = False
    ) -> list["FlowDocument"]:
        """List the flows of a project, sorted by update time (newest first).

        Args:
        ----
            project_id: Project identifier
            include_archived: Also return archived flows

        Returns:
        -------
            List of FlowDocument objects

        """
        return list(
            cls.find(
                _with_archive_filter({"project_id": project_id}, include_archived=include_archived),
                sort=[("updated_at", SortDirection.DESCENDING)],
            ).run()
        )

    @classmethod
    def delete_by_project_and_name(cls, project_id: str, name: str) -> bool:
        """Delete flow by project and name.

        Args:
        ----
            project_id: Project identifier
            name: Flow name

        Returns:
        -------
            True if deleted, False if not found

        """
        doc = cls.find_one({"project_id": project_id, "name": name}).run()
        if doc:
            doc.delete()
            return True
        return False

    @classmethod
    def find_by_user_and_name(
        cls, username: str, name: str, project_id: str
    ) -> "FlowDocument | None":
        """Find flow by username and name.

        Args:
        ----
            username: Username of the flow owner
            name: Flow name
            project_id: Optional project identifier

        Returns:
        -------
            FlowDocument if found, None otherwise

        """
        return cls.find_one({"project_id": project_id, "username": username, "name": name}).run()

    @classmethod
    def list_by_user(
        cls, username: str, project_id: str, *, include_archived: bool = False
    ) -> list["FlowDocument"]:
        """List the flows of a user, sorted by update time (newest first).

        Args:
        ----
            username: Username of the flow owner
            project_id: Optional project identifier
            include_archived: Also return archived flows

        Returns:
        -------
            List of FlowDocument objects

        """
        return list(
            cls.find(
                _with_archive_filter(
                    {"project_id": project_id, "username": username},
                    include_archived=include_archived,
                ),
                sort=[("updated_at", SortDirection.DESCENDING)],
            ).run()
        )

    @classmethod
    def delete_by_user_and_name(cls, username: str, name: str, project_id: str) -> bool:
        """Delete flow by username and name.

        Args:
        ----
            username: Username of the flow owner
            name: Flow name
            project_id: Optional project identifier

        Returns:
        -------
            True if deleted, False if not found

        """
        doc = cls.find_one({"project_id": project_id, "username": username, "name": name}).run()
        if doc:
            doc.delete()
            return True
        return False


def _with_archive_filter(query: dict[str, Any], *, include_archived: bool) -> dict[str, Any]:
    """Exclude archived flows unless asked; documents without the field count as active."""
    if include_archived:
        return query
    return {**query, "is_archived": {"$ne": True}}
