"""The calibration parameters an agent session commits, and the chip's backend apply lease.

Parameters are read through ``qdash.repository.calibration_state``; the lease lives in
``qdash.dbmodel.calibration.agent_parameter_state``. This module re-exports both for the session
services, with the lease listing the apply reconciliation reads, so those services never
touch the persistence models.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.dbmodel.calibration.agent_parameter_state import (
    LEASE_HOLDING_BACKEND_STATUSES,
    acquire_backend_apply_lock,
    release_backend_apply_lock,
)
from qdash.dbmodel.calibration.agent_session import AgentBackendApplyLockDocument
from qdash.repository.calibration_state import (
    CalibrationTarget,
    MongoCalibrationStateStore,
    StoredParameter,
    parameter_matches,
)

if TYPE_CHECKING:
    from qdash.repository.calibration_state import CalibrationStateStore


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


def list_apply_leases() -> list[dict[str, Any]]:
    """Every chip apply lease as stored (raw), in any project."""
    return list(AgentBackendApplyLockDocument.get_collection().find({}))


__all__ = [
    "LEASE_HOLDING_BACKEND_STATUSES",
    "StoredParameter",
    "acquire_backend_apply_lock",
    "list_apply_leases",
    "parameter_matches",
    "qubit_target",
    "read_parameter",
    "release_backend_apply_lock",
]
