"""The calibration parameters an agent session commits, and the chip's apply reservation.

Parameters are read and written through ``qdash.repository.calibration_state``, whose
compare-and-set writes refuse to overwrite a value another writer stored since the agent read
it. This module offers them to the session services with the reservation, so those services
never touch the persistence models.

The apply reservation (``AgentBackendApplyLockDocument``) admits one agent candidate backend
apply on a chip, reviewed or session-granted, from the API request until it settles. It does not
expire and orders agent applies only among themselves. While the worker writes, it also holds the
resource leases of ``qdash.repository.backend_apply_lease``, which exclude the other multi-step
writers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.calibration.agent_session import (
    AgentBackendApplyLockDocument,
    AgentCandidateCommitDocument,
)
from qdash.repository.calibration_state import (
    CalibrationTarget,
    MongoCalibrationStateStore,
    StoredParameter,
    parameter_matches,
)

if TYPE_CHECKING:
    from qdash.repository.calibration_state import CalibrationStateStore


# Backend apply states in which an apply keeps the chip reserved.
RESERVING_BACKEND_STATUSES = ("dispatching", "queued", "applying")


def qubit_target(project_id: str, chip_id: str, qid: str) -> CalibrationTarget:
    """The qubit an agent session commits parameters to."""
    return CalibrationTarget(project_id=project_id, chip_id=chip_id, qid=qid, target_type="qubit")


def read_parameter(
    project_id: str,
    chip_id: str,
    qid: str,
    name: str,
    *,
    store: CalibrationStateStore | None = None,
) -> StoredParameter | None:
    """The stored ``data.<name>`` of a qubit, raw; None when the qubit does not exist.

    Reads ``store``; None reads MongoDB.
    """
    data = (store or MongoCalibrationStateStore()).read_parameters(
        qubit_target(project_id, chip_id, qid), (name,)
    )
    return StoredParameter.of(data, name) if data is not None else None


def apply_lock_key(chip_id: str) -> str:
    """The reservation key of a chip; one per chip id, since parameter files are per chip."""
    return f"chip:{chip_id}"


def acquire_backend_apply_lock(
    *, project_id: str, chip_id: str, session_id: str, commit_id: str, token: str
) -> str | None:
    """Reserve the chip for one apply; None when reserved, else the commit it is reserved for.

    A reservation whose commit no longer has an unsettled apply with that token (it settled or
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
                "backend_status": {"$in": list(RESERVING_BACKEND_STATUSES)},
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
    """Whether the chip is reserved for the apply of ``commit_id`` with ``token``."""
    if token is None or token == "":
        return False
    found = AgentBackendApplyLockDocument.get_collection().find_one(
        {"lock_key": apply_lock_key(chip_id), "commit_id": commit_id, "token": token}
    )
    return found is not None


def release_backend_apply_lock(chip_id: str, commit_id: str, token: str | None) -> None:
    """Release the chip's reservation if it is this apply's."""
    if token is None or token == "":
        return
    AgentBackendApplyLockDocument.get_collection().delete_one(
        {"lock_key": apply_lock_key(chip_id), "commit_id": commit_id, "token": token}
    )


def list_apply_reservations() -> list[dict[str, Any]]:
    """Every chip's apply reservation as stored (raw), in any project."""
    return list(AgentBackendApplyLockDocument.get_collection().find({}))


__all__ = [
    "RESERVING_BACKEND_STATUSES",
    "StoredParameter",
    "acquire_backend_apply_lock",
    "apply_lock_key",
    "holds_backend_apply_lock",
    "list_apply_reservations",
    "parameter_matches",
    "qubit_target",
    "read_parameter",
    "release_backend_apply_lock",
]
