from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, IndexModel
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ExecutionLockClaim(BaseModel):
    """One execution's hardware-resource claim."""

    execution_id: str | None = None
    chip_id: str = ""
    resources: Annotated[list[str], Field(default_factory=list)]
    exclusive: bool = False
    # When the claim was first taken; claims recorded before this field existed have none.
    claimed_at: datetime | None = None


class ExecutionLockDocument(Document):
    """Document for the execution lock."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    locked: Annotated[bool, Field(default=False, description="Whether the execution is locked")]
    execution_id: Annotated[
        str | None, Field(default=None, description="Execution that currently owns the lock")
    ]
    claims: Annotated[
        list[ExecutionLockClaim],
        Field(default_factory=list, description="Concurrent hardware-resource claims"),
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="The system information"),
    ]

    class Settings:
        """Settings for the document."""

        name = "execution_lock"
        indexes: ClassVar = [
            IndexModel([("project_id", ASCENDING)], unique=True),
        ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    @classmethod
    def get_lock_status(cls, project_id: str) -> bool:
        """Get the lock status for a project, creating an unlocked record if absent."""
        doc = cls.find_one({"project_id": project_id}).run()
        if doc is None:
            doc = cls(project_id=project_id, locked=False)
            doc.save()
            return False
        return doc.locked

    @classmethod
    def set_lock(cls, lock: bool, project_id: str, execution_id: str | None = None) -> None:
        """Set the lock state for a project, recording or clearing the owning execution.

        When locking, ``execution_id`` is stored as the owner. When unlocking,
        the stored owner is always reset to ``None`` regardless of the value
        passed in.
        """
        timestamp = now()
        cls.get_collection().update_one(
            {"project_id": project_id},
            {
                "$set": {
                    "locked": lock,
                    "execution_id": execution_id if lock else None,
                    "claims": [],
                    "system_info.updated_at": timestamp,
                },
                "$setOnInsert": {"system_info.created_at": timestamp},
            },
            upsert=True,
        )

    @classmethod
    def try_lock(
        cls,
        project_id: str,
        execution_id: str | None = None,
        chip_id: str = "",
        resources: tuple[str, ...] = (),
        exclusive: bool = True,
    ) -> bool:
        """Acquire the lock atomically, unless another execution holds it.

        Reacquisition checks conflicts in the same atomic update as acquisition.
        Additional scopes are retained until the execution releases all its claims.
        A missing execution ID never identifies an existing owner. Legacy locks
        without claims remain project-wide until their owner releases them.
        A conflicting upsert is rejected by the unique project index.
        """
        collection = cls.get_collection()
        timestamp = now()
        if execution_id is not None:
            # Preserve a legacy owner's project-wide reservation without trusting
            # a separately read snapshot of ownership.
            result = collection.update_one(
                {
                    "project_id": project_id,
                    "locked": True,
                    "execution_id": execution_id,
                    "$or": [
                        {"claims": {"$exists": False}},
                        {"claims": {"$size": 0}},
                    ],
                },
                {"$set": {"system_info.updated_at": timestamp}},
            )
            if result.matched_count:
                return True

        conflict: dict[str, object] = {}
        if execution_id is not None:
            conflict["execution_id"] = {"$ne": execution_id}
        if chip_id:
            conflict["chip_id"] = {"$in": ["", chip_id]}
        if not exclusive:
            conflict["$or"] = [
                {"exclusive": True},
                {"resources": {"$in": list(resources)}},
            ]
        no_conflict: list[dict[str, object]] = [
            {"$or": [{"claims.0": {"$exists": True}}, {"locked": False}]},
            {"claims": {"$not": {"$elemMatch": conflict}}},
        ]
        claim = {
            "execution_id": execution_id,
            "chip_id": chip_id,
            "resources": list(resources),
            "exclusive": exclusive,
        }
        # The claim is added only where it is not held yet, in the same atomic update as the
        # conflict check: ``$addToSet`` alone would add a duplicate, since claimed_at differs.
        # Where it is held, the filter matches nothing and the upsert hits the unique index.
        query: dict[str, object] = {
            "project_id": project_id,
            "$and": [*no_conflict, {"claims": {"$not": {"$elemMatch": claim}}}],
        }
        # Raw pymongo bypasses the ODM encoding, so system_info is written explicitly.
        try:
            collection.update_one(
                query,
                {
                    "$set": {
                        "locked": True,
                        "execution_id": execution_id,
                        "system_info.updated_at": timestamp,
                    },
                    "$addToSet": {"claims": {**claim, "claimed_at": timestamp}},
                    "$setOnInsert": {
                        "project_id": project_id,
                        "system_info.created_at": timestamp,
                    },
                },
                upsert=True,
            )
        except DuplicateKeyError:
            # Reacquiring a claim already held keeps its entry and original claimed_at.
            held = collection.update_one(
                {
                    "project_id": project_id,
                    "$and": [*no_conflict, {"claims": {"$elemMatch": claim}}],
                },
                {"$set": {"system_info.updated_at": timestamp}},
            )
            return bool(held.matched_count)
        return True

    @classmethod
    def lock(cls, project_id: str, execution_id: str | None = None) -> None:
        """Acquire the lock for a project, optionally recording the owning execution."""
        cls.set_lock(lock=True, project_id=project_id, execution_id=execution_id)

    @classmethod
    def unlock(cls, project_id: str, execution_id: str | None = None) -> None:
        """Release one execution claim, or every claim for legacy callers."""
        collection = cls.get_collection()
        if execution_id is None:
            collection.update_one(
                {"project_id": project_id},
                {"$set": {"locked": False, "execution_id": None, "claims": []}},
            )
            return
        cls.release_claims(project_id, [execution_id])

    @classmethod
    def release_claims(
        cls,
        project_id: str,
        owner_ids: Iterable[str],
        *,
        release_unowned: bool = False,
    ) -> bool:
        """Drop the owners' claims and release the lock once no claim remains.

        When no claim was pulled, a legacy project-wide lock without claims is released
        only when it is held by one of ``owner_ids``, or is unowned and
        ``release_unowned`` is set. The top-level ``execution_id`` only mirrors the
        latest claim once claims exist, so it is not checked after a claim is pulled.

        Returns:
            Whether a claim was pulled or a legacy lock was released.
        """
        collection = cls.get_collection()
        owners = sorted(owner_ids)
        no_claims = {"$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}]}
        pulled = collection.update_one(
            {"project_id": project_id},
            {"$pull": {"claims": {"execution_id": {"$in": owners}}}},
        )
        if pulled.modified_count:
            collection.update_one(
                {"project_id": project_id, **no_claims},
                {"$set": {"locked": False, "execution_id": None}},
            )
            return True
        legacy_owners: list[str | None] = [None, *owners] if release_unowned else [*owners]
        released = collection.update_one(
            {"project_id": project_id, **no_claims, "execution_id": {"$in": legacy_owners}},
            {"$set": {"locked": False, "execution_id": None}},
        )
        return bool(released.modified_count)

    @classmethod
    def release_expired_claim(
        cls, project_id: str, execution_id: str, claimed_before: datetime
    ) -> bool:
        """Drop the owner's claim only if it was taken before ``claimed_before``.

        The age is checked in the same atomic update that pulls the claim, so an owner that
        renewed its ``claimed_at`` after a caller read the claim keeps it. The lock is
        released once no claim remains. A naive ``claimed_before`` is read as UTC.

        Returns:
            Whether the claim was pulled.
        """
        if claimed_before.tzinfo is None:
            claimed_before = claimed_before.replace(tzinfo=UTC)
        collection = cls.get_collection()
        pulled = collection.update_one(
            {"project_id": project_id},
            {
                "$pull": {
                    "claims": {
                        "execution_id": execution_id,
                        "claimed_at": {"$lt": claimed_before.astimezone(UTC)},
                    }
                }
            },
        )
        if not pulled.modified_count:
            return False
        collection.update_one(
            {
                "project_id": project_id,
                "$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}],
            },
            {"$set": {"locked": False, "execution_id": None}},
        )
        return True
