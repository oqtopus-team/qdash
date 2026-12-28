"""Flow repository implementation."""

from enum import Enum, auto
from typing import Any, Final, Literal, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.execution.flow import FlowDocument
from qdash.dbmodel.odm import SortDirection
from qdash.repository.lookups import user_id_for_username

# The stored flow this repository returns and accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
FlowRecord: TypeAlias = FlowDocument


class Unset(Enum):
    """The type of :data:`UNSET`."""

    TOKEN = auto()


# Marks an ``update_flow`` argument the caller left out where None is a value to store.
UNSET: Final = Unset.TOKEN


class DuplicateFlowError(Exception):
    """The project already stores a flow with this name (its unique index rejected the write)."""


def _with_archive_filter(query: dict[str, Any], *, include_archived: bool) -> dict[str, Any]:
    """Exclude archived flows unless asked; documents without the field count as active."""
    if include_archived:
        return query
    return {**query, "is_archived": {"$ne": True}}


class MongoFlowRepository:
    """MongoDB implementation of Flow repository."""

    def find_by_user_and_name(
        self, username: str, name: str, project_id: str
    ) -> FlowDocument | None:
        """Find flow by username and name.

        Args:
            username: Username of the flow owner
            name: Flow name
            project_id: Project identifier

        Returns:
            FlowDocument if found, None otherwise
        """
        return FlowDocument.find_one(
            {"project_id": project_id, "username": username, "name": name}
        ).run()

    def find_by_project_and_name(self, project_id: str, name: str) -> FlowDocument | None:
        """Find flow by project and name.

        Args:
            project_id: Project identifier
            name: Flow name

        Returns:
            FlowDocument if found, None otherwise
        """
        return FlowDocument.find_one({"project_id": project_id, "name": name}).run()

    def get_flow_code(self, project_id: str, name: str) -> str | None:
        """Return the stored source of a flow.

        Args:
            project_id: Project identifier
            name: Flow name

        Returns:
            The flow's source, or None when the flow does not exist
        """
        flow = self.find_by_project_and_name(project_id, name)
        return None if flow is None else flow.code

    def list_by_user(
        self, username: str, project_id: str, *, include_archived: bool = False
    ) -> list[FlowDocument]:
        """List the flows of a user, sorted by update time (newest first).

        Args:
            username: Username of the flow owner
            project_id: Project identifier
            include_archived: Also return archived flows

        Returns:
            List of FlowDocument objects
        """
        return list(
            FlowDocument.find(
                _with_archive_filter(
                    {"project_id": project_id, "username": username},
                    include_archived=include_archived,
                ),
                sort=[("updated_at", SortDirection.DESCENDING)],
            ).run()
        )

    def list_by_project(
        self, project_id: str, *, include_archived: bool = False
    ) -> list[FlowDocument]:
        """List the flows of a project, sorted by update time (newest first).

        Args:
            project_id: Project identifier
            include_archived: Also return archived flows

        Returns:
            List of FlowDocument objects
        """
        return list(
            FlowDocument.find(
                _with_archive_filter({"project_id": project_id}, include_archived=include_archived),
                sort=[("updated_at", SortDirection.DESCENDING)],
            ).run()
        )

    def insert(self, flow: FlowDocument) -> None:
        """Insert a new flow document.

        Args:
            flow: Flow document to insert
        """
        flow.insert()

    def save(self, flow: FlowDocument) -> None:
        """Save (update) an existing flow document.

        Args:
            flow: Flow document to save
        """
        flow.save()

    def delete_by_user_and_name(self, username: str, name: str, project_id: str) -> bool:
        """Delete flow by username and name.

        Args:
            username: Username of the flow owner
            name: Flow name
            project_id: Project identifier

        Returns:
            True if deleted, False if not found
        """
        doc = FlowDocument.find_one(
            {"project_id": project_id, "username": username, "name": name}
        ).run()
        if doc:
            doc.delete()
            return True
        return False

    def delete_by_project_and_name(self, project_id: str, name: str) -> bool:
        """Delete flow by project and name.

        Args:
            project_id: Project identifier
            name: Flow name

        Returns:
            True if deleted, False if not found
        """
        doc = FlowDocument.find_one({"project_id": project_id, "name": name}).run()
        if doc:
            doc.delete()
            return True
        return False

    def create_flow(
        self,
        project_id: str,
        name: str,
        username: str,
        chip_id: str,
        description: str,
        flow_function_name: str,
        default_parameters: dict[str, Any],
        file_path: str,
        deployment_id: str | None,
        tags: list[str],
        default_run_parameters: dict[str, Any] | None = None,
        folder: str = "",
        code: str = "",
        backend: str | None = None,
    ) -> FlowDocument:
        """Create a new flow document.

        Args:
            project_id: Project identifier
            name: Flow name
            username: Owner username
            chip_id: Target chip ID
            description: Flow description
            flow_function_name: Entry point function name
            default_parameters: Default parameters for execution
            file_path: Display path of the flow
            deployment_id: Prefect deployment ID, or None until one is registered
            tags: Tags for categorization
            default_run_parameters: Default run parameters for all tasks
            folder: Folder path inside the creator's space (empty = root)
            code: Python source of the flow
            backend: Backend whose work pool runs the flow; None uses the default backend

        Returns:
            Created FlowDocument

        Raises:
            DuplicateFlowError: The project already stores a flow with this name.
        """
        flow_doc = FlowDocument(
            project_id=project_id,
            name=name,
            user_id=user_id_for_username(username),
            username=username,
            chip_id=chip_id,
            description=description,
            flow_function_name=flow_function_name,
            default_parameters=default_parameters,
            default_run_parameters=default_run_parameters or {},
            file_path=file_path,
            code=code,
            deployment_id=deployment_id,
            tags=tags,
            folder=folder,
            backend=backend,
        )
        try:
            flow_doc.insert()
        except DuplicateKeyError as exc:
            raise DuplicateFlowError(name) from exc
        return flow_doc

    def update_flow(
        self,
        flow: FlowDocument,
        description: str | None = None,
        chip_id: str | None = None,
        flow_function_name: str | None = None,
        default_parameters: dict[str, Any] | None = None,
        default_run_parameters: dict[str, Any] | None = None,
        file_path: str | None = None,
        deployment_id: str | None = None,
        tags: list[str] | None = None,
        folder: str | None = None,
        code: str | None = None,
        backend: str | Literal[Unset.TOKEN] | None = UNSET,
    ) -> FlowDocument:
        """Update an existing flow document.

        Args:
            flow: Flow document to update
            description: New description (optional)
            chip_id: New chip ID (optional)
            flow_function_name: New function name (optional)
            default_parameters: New parameters (optional)
            default_run_parameters: New run parameters (optional)
            file_path: New display path (optional)
            deployment_id: New deployment ID (optional)
            tags: New tags (optional)
            folder: New folder path (optional)
            code: New Python source (optional)
            backend: New target backend; omitted keeps the stored one and None clears it
                (back to the deployment default backend)

        Returns:
            Updated FlowDocument
        """
        candidates: dict[str, Any] = {
            "description": description,
            "chip_id": chip_id,
            "flow_function_name": flow_function_name,
            "default_parameters": default_parameters,
            "default_run_parameters": default_run_parameters,
            "file_path": file_path,
            "deployment_id": deployment_id,
            "tags": tags,
            "folder": folder,
            "code": code,
        }
        fields = {key: value for key, value in candidates.items() if value is not None}
        if backend is not UNSET:
            fields["backend"] = backend
        fields["updated_at"] = now()
        # Scope the write to the edited fields so a concurrent archive or restore keeps its
        # is_archived and archived_at values.
        flow.set(fields)
        return flow

    def set_archived(self, flow: FlowDocument, *, is_archived: bool) -> FlowDocument:
        """Archive or restore a flow.

        Archiving keeps the first ``archived_at`` when the flow is already archived;
        restoring clears it.

        Args:
            flow: Flow document to update
            is_archived: Whether the flow should be archived

        Returns:
            Updated FlowDocument
        """
        timestamp = now()
        fields: dict[str, Any] = {"is_archived": is_archived, "updated_at": timestamp}
        if not is_archived:
            fields["archived_at"] = None
        elif not flow.is_archived or flow.archived_at is None:
            fields["archived_at"] = timestamp
        # Only the archive fields are written, so a concurrent edit of the flow's metadata
        # (deployment, tags, folder) is not overwritten by this stale document.
        flow.set(fields)
        return flow

    def find_one(self, query: dict[str, Any]) -> FlowDocument | None:
        """Find a single flow document by query.

        Args:
            query: MongoDB query dict

        Returns:
            FlowDocument if found, None otherwise
        """
        return FlowDocument.find_one(query).run()
