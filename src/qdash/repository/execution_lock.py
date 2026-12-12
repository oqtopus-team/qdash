"""MongoDB implementation of ExecutionLockRepository.

This module provides the concrete MongoDB implementation for execution
lock operations.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias

from qdash.common.execution_resources import ExecutionResourceScope, scopes_conflict
from qdash.dbmodel.execution_lock import ExecutionLockDocument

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
        status = ExecutionLockDocument.get_lock_status(project_id=project_id)
        return status is True

    def get_lock_status(self, project_id: str) -> bool | None:
        """Get the raw lock status.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        bool | None
            True if locked, False if unlocked, None if no lock record exists

        """
        result: bool | None = ExecutionLockDocument.get_lock_status(project_id=project_id)
        return result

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
        return ExecutionLockDocument.try_lock(
            project_id=project_id,
            execution_id=execution_id,
            chip_id=chip_id,
            resources=resources,
            exclusive=exclusive,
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
        ExecutionLockDocument.lock(project_id=project_id, execution_id=execution_id)

    def unlock(self, project_id: str, execution_id: str | None = None) -> None:
        """Release the execution lock.

        Parameters
        ----------
        project_id : str
            The project identifier

        """
        ExecutionLockDocument.unlock(project_id=project_id, execution_id=execution_id)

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
        collection = ExecutionLockDocument.get_collection()
        owners = sorted(owner_ids)
        pulled = collection.update_one(
            {"project_id": project_id},
            {"$pull": {"claims": {"execution_id": {"$in": owners}}}},
        )
        no_claims = {"$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}]}
        if pulled.modified_count:
            # The top-level owner only mirrors the latest claim once claims exist.
            collection.update_one(
                {"project_id": project_id, **no_claims},
                {"$set": {"locked": False, "execution_id": None}},
            )
            return
        collection.update_one(
            {"project_id": project_id, **no_claims, "execution_id": {"$in": [None, *owners]}},
            {"$set": {"locked": False, "execution_id": None}},
        )
