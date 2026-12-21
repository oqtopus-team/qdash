"""MongoDB repository for project-defined calibration tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.user_task import UserTaskDocument

# The stored task this repository returns and accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
UserTaskRecord: TypeAlias = UserTaskDocument


class UserTaskExistsError(Exception):
    """A task with the same project, backend, and name is already registered."""


@dataclass(frozen=True)
class UserTaskMetadata:
    """What the API read from a task's source; stored next to it for the catalog."""

    class_name: str
    task_type: str | None
    description: str | None
    documentation: dict[str, Any] | None
    input_parameters: dict[str, dict[str, Any]]
    run_parameters: dict[str, dict[str, Any]]
    output_parameters: list[str]

    def fields(self) -> dict[str, Any]:
        """The document fields this metadata sets."""
        return {
            "class_name": self.class_name,
            "task_type": self.task_type,
            "description": self.description,
            "documentation": self.documentation,
            "input_parameters": self.input_parameters,
            "run_parameters": self.run_parameters,
            "output_parameters": self.output_parameters,
        }


class MongoUserTaskRepository:
    """CRUD helpers for UserTaskDocument, always scoped to one project."""

    @staticmethod
    def is_connected() -> bool:
        """Whether the user task collection is bound to a database."""
        return UserTaskDocument.is_bound()

    def find_tasks(
        self, *, project_id: str, backend: str | None = None, enabled_only: bool = False
    ) -> list[UserTaskDocument]:
        """The project's tasks, ordered by backend and task name."""
        query: dict[str, Any] = {"project_id": project_id}
        if backend is not None:
            query["backend"] = backend
        if enabled_only:
            query["enabled"] = True
        docs = list(UserTaskDocument.find(query).run())
        docs.sort(key=lambda doc: (doc.backend, doc.task_name))
        return docs

    def get(self, *, project_id: str, backend: str, task_name: str) -> UserTaskDocument | None:
        return UserTaskDocument.find_one(
            {"project_id": project_id, "backend": backend, "task_name": task_name}
        ).run()

    def insert(self, doc: UserTaskDocument) -> UserTaskDocument:
        """Store a new task.

        Raises:
            UserTaskExistsError: The project already has a task of this backend and name.
        """
        try:
            doc.insert()
        except DuplicateKeyError as exc:
            raise UserTaskExistsError(doc.task_name) from exc
        return doc

    def update_source(
        self,
        doc: UserTaskDocument,
        *,
        source: str,
        metadata: UserTaskMetadata,
        updated_by: str,
        expected_revision: int,
    ) -> bool:
        """Store new source and its metadata as the next revision.

        The write applies only while the stored task is still at ``expected_revision``, so of
        two saves that read the same revision exactly one succeeds. Returns False, writing
        nothing, when another save landed first or the task is gone.
        """
        result = UserTaskDocument.get_collection().update_one(
            {"_id": doc.id, "revision": expected_revision},
            {
                "$set": {
                    "source": source,
                    **metadata.fields(),
                    "updated_by": updated_by,
                    "system_info.updated_at": now(),
                },
                "$inc": {"revision": 1},
            },
        )
        return bool(result.matched_count)

    def set_enabled(self, doc: UserTaskDocument, *, enabled: bool, updated_by: str) -> bool:
        """Enable or disable a task; False when it is gone."""
        result = UserTaskDocument.get_collection().update_one(
            {"_id": doc.id},
            {
                "$set": {
                    "enabled": enabled,
                    "updated_by": updated_by,
                    "system_info.updated_at": now(),
                }
            },
        )
        return bool(result.matched_count)

    def delete(self, *, project_id: str, backend: str, task_name: str) -> bool:
        """Delete a task; False when it does not exist."""
        result = UserTaskDocument.get_collection().delete_one(
            {"project_id": project_id, "backend": backend, "task_name": task_name}
        )
        return bool(result.deleted_count)
