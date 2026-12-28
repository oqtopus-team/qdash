"""Forum category and label repositories."""

from dataclasses import dataclass
from typing import Any, TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.workspace.forum import ForumCategoryDocument, ForumLabelDocument

__all__ = [
    "LIVE_LABEL_FILTER",
    "ForumCategoryRecord",
    "ForumLabelPresence",
    "ForumLabelRecord",
    "MongoForumCategoryRepository",
    "MongoForumLabelRepository",
]

# The stored category and label this module returns and accepts. Services name them through
# these aliases so they depend on the repository's contract, not on the persistence model.
ForumCategoryRecord: TypeAlias = ForumCategoryDocument
ForumLabelRecord: TypeAlias = ForumLabelDocument

# Matches labels that are not deleted; rows created before ``is_deleted`` lack the field.
LIVE_LABEL_FILTER: dict[str, Any] = {"is_deleted": {"$ne": True}}


@dataclass(frozen=True)
class ForumLabelPresence:
    """The key, name, and deletion state of one stored label row, live or deleted."""

    key: str
    name: str
    is_deleted: bool


class MongoForumCategoryRepository:
    """MongoDB access to project forum categories."""

    def has_any(self, project_id: str) -> bool:
        """Return whether the project has any category row, archived or not."""
        return ForumCategoryDocument.find({"project_id": project_id}).count() > 0

    def find(
        self, project_id: str, key: str, *, active_only: bool = False
    ) -> ForumCategoryDocument | None:
        """Return the category *key*; with *active_only*, only when it is not archived."""
        query: dict[str, Any] = {"project_id": project_id, "key": key}
        if active_only:
            query["is_archived"] = False
        return ForumCategoryDocument.find_one(query).run()

    def insert_if_absent(self, category: ForumCategoryDocument) -> bool:
        """Insert *category*; return False when its project/key is already taken."""
        try:
            category.insert()
        except DuplicateKeyError:
            return False
        return True

    def list_ordered(
        self, project_id: str, *, include_archived: bool
    ) -> list[ForumCategoryDocument]:
        """Return the project's categories in display order."""
        query: dict[str, Any] = {"project_id": project_id}
        if not include_archived:
            query["is_archived"] = False
        return (
            ForumCategoryDocument.find(query)
            .sort(
                [
                    ("sort_order", SortDirection.ASCENDING),
                    ("system_info.created_at", SortDirection.ASCENDING),
                ]
            )
            .to_list()
        )

    def max_sort_order(self, project_id: str) -> int | None:
        """Return the largest category sort order of the project, or None without categories."""
        docs = (
            ForumCategoryDocument.find({"project_id": project_id})
            .sort("-sort_order")
            .limit(1)
            .to_list()
        )
        return docs[0].sort_order if docs else None

    def count_active(self, project_id: str) -> int:
        """Return the number of categories of the project that are not archived."""
        return ForumCategoryDocument.find({"project_id": project_id, "is_archived": False}).count()

    def save(self, category: ForumCategoryDocument) -> None:
        """Replace a stored category with *category*."""
        category.save()


class MongoForumLabelRepository:
    """MongoDB access to project forum labels.

    A deleted default label stays as a row with ``is_deleted`` set so its key remains taken
    in the unique project/key index; see :class:`ForumLabelDocument`.
    """

    def list_presence(self, project_id: str) -> list[ForumLabelPresence]:
        """Return the key, name, and deletion state of every label row of the project."""
        rows = ForumLabelDocument.get_collection().find(
            {"project_id": project_id}, {"key": 1, "name": 1, "is_deleted": 1}
        )
        return [
            ForumLabelPresence(
                key=row["key"],
                name=str(row.get("name", "")),
                is_deleted=bool(row.get("is_deleted")),
            )
            for row in rows
        ]

    def insert_if_absent(self, label: ForumLabelDocument) -> bool:
        """Insert *label*; return False when its project/key already has a row."""
        try:
            label.insert()
        except DuplicateKeyError:
            return False
        return True

    def find_live(self, project_id: str, key: str) -> ForumLabelDocument | None:
        """Return the live label *key* of the project."""
        return ForumLabelDocument.find_one(
            {"project_id": project_id, "key": key, **LIVE_LABEL_FILTER}
        ).run()

    def list_live_by_keys(self, project_id: str, keys: list[str]) -> list[ForumLabelDocument]:
        """Return the project's live labels whose key is in *keys*."""
        return ForumLabelDocument.find(
            {"project_id": project_id, "key": {"$in": keys}, **LIVE_LABEL_FILTER}
        ).to_list()

    def list_live(self, project_id: str) -> list[ForumLabelDocument]:
        """Return the project's live labels, oldest first."""
        return (
            ForumLabelDocument.find({"project_id": project_id, **LIVE_LABEL_FILTER})
            .sort(
                [
                    ("system_info.created_at", SortDirection.ASCENDING),
                    ("_id", SortDirection.ASCENDING),
                ]
            )
            .to_list()
        )

    def list_live_unordered(self, project_id: str) -> list[ForumLabelDocument]:
        """Return the project's live labels in storage order."""
        return ForumLabelDocument.find({"project_id": project_id, **LIVE_LABEL_FILTER}).to_list()

    def list_all(self, project_id: str) -> list[ForumLabelDocument]:
        """Return every label row of the project, deleted ones included."""
        return ForumLabelDocument.find({"project_id": project_id}).to_list()

    def restore_deleted(
        self,
        *,
        project_id: str,
        key: str,
        name: str,
        description: str,
        color: str,
        system_info: SystemInfoModel,
    ) -> bool:
        """Turn the deleted row *key* back into a live label in one conditional update.

        Returns False, changing nothing, when the row is no longer deleted.
        """
        result = ForumLabelDocument.get_collection().update_one(
            {"project_id": project_id, "key": key, "is_deleted": True},
            {
                "$set": {
                    "name": name,
                    "description": description,
                    "color": color,
                    "is_deleted": False,
                    "system_info": {
                        "created_at": system_info.created_at,
                        "updated_at": system_info.updated_at,
                    },
                }
            },
        )
        return result.modified_count == 1

    def update_live_fields(self, label: ForumLabelDocument) -> bool:
        """Write *label*'s editable fields while it is still live; return whether it was.

        A conditional ``$set`` instead of save(): replacing the whole row could undo a
        delete that ran after the label was read.
        """
        result = ForumLabelDocument.get_collection().update_one(
            {"_id": label.id, **LIVE_LABEL_FILTER},
            {
                "$set": {
                    "name": label.name,
                    "description": label.description,
                    "color": label.color,
                    "system_info.updated_at": label.system_info.updated_at,
                }
            },
        )
        return result.matched_count > 0

    def mark_deleted(self, project_id: str, key: str) -> bool:
        """Keep the live label *key* as a deleted row; return whether it was live."""
        result = ForumLabelDocument.get_collection().update_one(
            {"project_id": project_id, "key": key, **LIVE_LABEL_FILTER},
            {"$set": {"is_deleted": True, "system_info.updated_at": now()}},
        )
        return result.matched_count == 1

    def remove(self, project_id: str, key: str) -> bool:
        """Delete the live label row *key*; return whether it existed."""
        result = ForumLabelDocument.get_collection().delete_one(
            {"project_id": project_id, "key": key, **LIVE_LABEL_FILTER}
        )
        return result.deleted_count == 1
