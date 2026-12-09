"""The calibration parameters an agent session commits, and the chip's backend apply lease.

The compare-and-set write of one parameter and the lease live in
``qdash.dbmodel.agent_parameter_state``; this module re-exports them for the session services,
with the whole-qubit reads and writes a candidate-set commit makes and the lease listing the
apply reconciliation reads, so those services never touch the persistence models.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.dbmodel.agent_parameter_state import (
    LEASE_HOLDING_BACKEND_STATUSES,
    StoredParameter,
    acquire_backend_apply_lock,
    compare_and_set_parameter,
    parameter_matches,
    read_parameter,
    release_backend_apply_lock,
)
from qdash.dbmodel.agent_session import AgentBackendApplyLockDocument
from qdash.dbmodel.qubit import QubitDocument

if TYPE_CHECKING:
    from collections.abc import Mapping


def read_qubit_data(project_id: str, chip_id: str, qid: str) -> dict[str, Any] | None:
    """The stored ``data`` of a qubit, or None when the qubit does not exist."""
    qubit = QubitDocument.find_one({"project_id": project_id, "chip_id": chip_id, "qid": qid}).run()
    return qubit.data if qubit is not None else None


def update_qubit_parameters(
    *,
    project_id: str,
    chip_id: str,
    qid: str,
    parameters: Mapping[str, Any],
    username: str,
) -> dict[str, Any]:
    """Write ``parameters`` to a qubit in one save; returns its ``data`` after the save.

    A read-modify-write of the whole qubit (``QubitDocument.update_calib_data``), as a
    reviewed candidate-set commit makes it.
    """
    updated = QubitDocument.update_calib_data(
        username=username,
        qid=qid,
        chip_id=chip_id,
        output_parameters=dict(parameters),
        project_id=project_id,
    )
    return updated.data


def list_apply_leases() -> list[dict[str, Any]]:
    """Every chip apply lease as stored (raw), in any project."""
    return list(AgentBackendApplyLockDocument.get_collection().find({}))


__all__ = [
    "LEASE_HOLDING_BACKEND_STATUSES",
    "StoredParameter",
    "acquire_backend_apply_lock",
    "compare_and_set_parameter",
    "list_apply_leases",
    "parameter_matches",
    "read_parameter",
    "read_qubit_data",
    "release_backend_apply_lock",
    "update_qubit_parameters",
]
