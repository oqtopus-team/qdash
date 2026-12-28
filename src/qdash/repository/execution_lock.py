"""MongoDB implementation of ExecutionLockRepository.

This module provides the concrete MongoDB implementation for execution
lock operations.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.common.execution_resources import ExecutionResourceScope, scopes_conflict
from qdash.common.utils.datetime import now
from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument

logger = logging.getLogger(__name__)

# The stored lock record this repository returns. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
ExecutionLockRecord: TypeAlias = ExecutionLockDocument


@dataclass(frozen=True, slots=True)
class LockClaimInfo:
    """One outstanding claim's owner and when it was taken.

    ``claimed_at`` falls back to the lock record's last update for a claim recorded before
    claims carried a timestamp, and for a legacy project-wide reservation without claims.
    """

    execution_id: str
    claimed_at: datetime


def _aware(moment: datetime) -> datetime:
    """MongoDB returns naive datetimes that are UTC; compare them as UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


class MongoExecutionLockRepository:
    """MongoDB implementation of ExecutionLockRepository.

    This class provides mutual exclusion for calibration sessions.
    Only one calibration can run per project at a time.

    Example
    -------
        >>> repo = MongoExecutionLockRepository()
        >>> if not repo.is_locked(project_id="proj-1"):
        ...     repo.lock(project_id="proj-1")
        ...     try:
        ...         # run calibration
        ...     finally:
        ...         repo.unlock(project_id="proj-1")

    """

    def is_locked(self, project_id: str) -> bool:
        """Check if the project is currently locked.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        bool
            True if locked, False otherwise

        """
        return self.get_lock_status(project_id) is True

    def get_lock_status(self, project_id: str) -> bool:
        """Get the lock status for a project, creating an unlocked record if absent.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        bool
            True if locked, False if unlocked

        """

        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None:
            doc = ExecutionLockDocument(project_id=project_id, locked=False)
            doc.save()
            return False
        return doc.locked

    def list_owner_execution_ids(self, project_id: str) -> list[str]:
        """List distinct owners of outstanding claims, including legacy reservations."""
        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None or not doc.locked:
            return []
        owners = [claim.execution_id for claim in doc.claims]
        if not doc.claims:
            owners.append(doc.execution_id)
        return sorted({owner for owner in owners if owner is not None})

    def list_claims(self, project_id: str) -> list[LockClaimInfo]:
        """List outstanding owned claims with their age, for stale-claim reconciliation."""
        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None or not doc.locked:
            return []
        fallback = _aware(doc.system_info.updated_at)
        if not doc.claims:
            if doc.execution_id is None:
                return []
            return [LockClaimInfo(doc.execution_id, fallback)]
        oldest: dict[str, datetime] = {}
        for claim in doc.claims:
            if claim.execution_id is None:
                continue
            claimed_at = _aware(claim.claimed_at) if claim.claimed_at is not None else fallback
            current = oldest.get(claim.execution_id)
            if current is None or claimed_at < current:
                oldest[claim.execution_id] = claimed_at
        return [LockClaimInfo(owner, claimed_at) for owner, claimed_at in sorted(oldest.items())]

    def list_locked_projects(self) -> list[str]:
        """List the projects whose execution lock is currently held."""
        collection = ExecutionLockDocument.get_collection()
        return sorted(
            {str(doc["project_id"]) for doc in collection.find({"locked": True}, {"project_id": 1})}
        )

    def has_conflict(self, project_id: str, scope: ExecutionResourceScope) -> bool:
        """Inspect current claims without acquiring a lock or creating a record."""
        doc = ExecutionLockDocument.find_one({"project_id": project_id}).run()
        if doc is None:
            return False
        if not doc.claims:
            return doc.locked
        return any(
            scopes_conflict(
                scope,
                ExecutionResourceScope(claim.chip_id, tuple(claim.resources), claim.exclusive),
            )
            for claim in doc.claims
        )

    def try_lock(
        self,
        project_id: str,
        execution_id: str | None = None,
        chip_id: str = "",
        resources: tuple[str, ...] = (),
        exclusive: bool = True,
    ) -> bool:
        """Atomically acquire the execution lock, unless another execution holds it.

        Reacquisition checks conflicts in the same atomic update as acquisition.
        Additional scopes are retained until the execution releases all its claims.
        A missing execution ID never identifies an existing owner. Legacy locks
        without claims remain project-wide until their owner releases them.
        A conflicting upsert is rejected by the unique project index.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str | None
            The execution that will own the lock

        Returns
        -------
        bool
            True when the lock was acquired or already owned, False when held

        """
        collection = ExecutionLockDocument.get_collection()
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

    def _set_lock(self, lock: bool, project_id: str, execution_id: str | None = None) -> None:
        """Set the lock state for a project, recording or clearing the owning execution.

        When locking, ``execution_id`` is stored as the owner. When unlocking,
        the stored owner is always reset to ``None`` regardless of the value
        passed in.
        """
        timestamp = now()
        ExecutionLockDocument.get_collection().update_one(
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

    def lock(self, project_id: str, execution_id: str | None = None) -> None:
        """Acquire the execution lock.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str | None
            The execution that owns the lock, if known

        """
        self._set_lock(lock=True, project_id=project_id, execution_id=execution_id)

    def unlock(self, project_id: str, execution_id: str | None = None) -> None:
        """Release one execution claim, or every claim for legacy callers.

        Parameters
        ----------
        project_id : str
            The project identifier

        """
        collection = ExecutionLockDocument.get_collection()
        if execution_id is None:
            collection.update_one(
                {"project_id": project_id},
                {"$set": {"locked": False, "execution_id": None, "claims": []}},
            )
            return
        self.release_claims(project_id, [execution_id])

    def unlock_if_expired(
        self, project_id: str, execution_id: str, claimed_before: datetime
    ) -> bool:
        """Release the owner's claim only if it is still older than ``claimed_before``.

        The age is checked in the same atomic update that pulls the claim, so an owner that
        renewed its ``claimed_at`` after a caller read the claim keeps it. The lock is
        released once no claim remains. A naive ``claimed_before`` is read as UTC.

        Returns whether the claim was released.
        """
        if claimed_before.tzinfo is None:
            claimed_before = claimed_before.replace(tzinfo=UTC)
        collection = ExecutionLockDocument.get_collection()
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

    def find_by_project(self, project_id: str) -> ExecutionLockDocument | None:
        """Return the project's lock record, or None when it has never been locked."""
        return ExecutionLockDocument.find_one({"project_id": project_id}).run()

    def list_held_or_claimed(self) -> list[ExecutionLockDocument]:
        """List lock records that are held or still carry claims, ordered by project ID."""
        docs = ExecutionLockDocument.find(
            {"$or": [{"locked": True}, {"claims.0": {"$exists": True}}]}
        ).run()
        return sorted(docs, key=lambda doc: doc.project_id)

    def release_owners(self, project_id: str, owner_ids: Iterable[str]) -> None:
        """Drop the owners' claims and release the lock once no claim remains.

        A legacy project-wide lock without claims is released only when it is unowned or
        held by one of ``owner_ids``.
        """
        self.release_claims(project_id, owner_ids, release_unowned=True)

    def release_claims(
        self,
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
        collection = ExecutionLockDocument.get_collection()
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
