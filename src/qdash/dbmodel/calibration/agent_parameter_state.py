"""The backend apply lease of agent candidate applies.

The apply lease (``AgentBackendApplyLockDocument``) serializes every agent candidate backend
apply on a chip, reviewed or session-granted, from its reservation until it settles. Workflow
runs that write parameter files themselves (``update_params``) do not take the lease, so
the lease orders agent applies only among themselves.

The calibration parameters an agent commits are read and written through
``qdash.repository.calibration_state``, whose compare-and-set writes refuse to overwrite a
value another writer stored since the agent read it.
"""

from __future__ import annotations

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.calibration.agent_session import (
    AgentBackendApplyLockDocument,
    AgentCandidateCommitDocument,
)

# Backend apply states in which an apply holds the chip's lease.
LEASE_HOLDING_BACKEND_STATUSES = ("dispatching", "queued", "applying")


def apply_lock_key(chip_id: str) -> str:
    """The lease key of a chip; one per chip id, since parameter files are per chip."""
    return f"chip:{chip_id}"


def acquire_backend_apply_lock(
    *, project_id: str, chip_id: str, session_id: str, commit_id: str, token: str
) -> str | None:
    """Take the chip's apply lease for one reserved apply; None when taken, else the holder.

    A lease whose holder no longer holds an apply reservation with that token (it settled or
    was released, and its own release did not happen) is stale; it is removed with a
    compare-and-delete and the insert is tried once more.
    """
    key = apply_lock_key(chip_id)
    collection = AgentBackendApplyLockDocument.get_collection()
    record = {
        "lock_key": key,
        "project_id": project_id,
        "chip_id": chip_id,
        "session_id": session_id,
        "commit_id": commit_id,
        "token": token,
        "acquired_at": now(),
    }
    for _ in range(2):
        try:
            collection.insert_one(dict(record))
        except DuplicateKeyError:
            holder = collection.find_one({"lock_key": key})
        else:
            return None
        if holder is None:
            continue
        if holder.get("commit_id") == commit_id and holder.get("token") == token:
            return None
        holding = AgentCandidateCommitDocument.get_collection().find_one(
            {
                "commit_id": holder.get("commit_id"),
                "backend_dispatch_token": holder.get("token"),
                "backend_status": {"$in": list(LEASE_HOLDING_BACKEND_STATUSES)},
            },
            {"commit_id": 1},
        )
        if holding is not None:
            return str(holder.get("commit_id"))
        collection.delete_one(
            {"lock_key": key, "commit_id": holder.get("commit_id"), "token": holder.get("token")}
        )
    holder = collection.find_one({"lock_key": key})
    return str(holder.get("commit_id")) if holder is not None else "unknown"


def holds_backend_apply_lock(chip_id: str, commit_id: str, token: str | None) -> bool:
    """Whether the apply of ``commit_id`` with ``token`` holds the chip's lease."""
    if token is None or token == "":
        return False
    found = AgentBackendApplyLockDocument.get_collection().find_one(
        {"lock_key": apply_lock_key(chip_id), "commit_id": commit_id, "token": token}
    )
    return found is not None


def release_backend_apply_lock(chip_id: str, commit_id: str, token: str | None) -> None:
    """Release the chip's lease if this apply holds it."""
    if token is None or token == "":
        return
    AgentBackendApplyLockDocument.get_collection().delete_one(
        {"lock_key": apply_lock_key(chip_id), "commit_id": commit_id, "token": token}
    )
