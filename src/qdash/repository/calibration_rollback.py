"""Calibration value writes that restore the previous values when the write fails.

A calibration repository updates a qubit's or coupling's current values and then writes a
history snapshot. When a later step of that write fails, the current values must not keep
the half-applied edit; this module restores them unless another writer changed them first.
"""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.qubit import QubitDocument


def update_calib_data_restoring_on_failure(
    *,
    is_coupling: bool,
    project_id: str,
    chip_id: str,
    qid: str,
    parameters: dict[str, Any],
    write: Callable[[], object],
) -> None:
    """Run ``write`` and put the touched values back if it raises.

    ``write`` applies ``parameters`` to the qubit or coupling ``qid`` of the chip. Raises
    ``ValueError`` when the target does not exist, the error from ``write`` after the values
    are restored (or when they were never changed), and ``RuntimeError`` when the restore
    itself is unsafe because the values changed concurrently or the target was removed.
    """
    document = CouplingDocument if is_coupling else QubitDocument
    collection = document.get_collection()
    query = {"project_id": project_id, "chip_id": chip_id, "qid": qid}
    before = collection.find_one(query)
    if before is None:
        raise ValueError(f"Calibration target {qid} not found in chip {chip_id}")
    previous = deepcopy(before.get("data", {}))
    expected = document.merge_calib_data(deepcopy(previous), deepcopy(parameters))
    try:
        write()
    except Exception as exc:
        current = collection.find_one({"_id": before["_id"]})
        if current is None:
            raise RuntimeError("Calibration rollback failed: target was removed") from exc
        data = current.get("data", {})
        if all(data.get(key) == previous.get(key) for key in parameters):
            raise
        if any(data.get(key) != expected.get(key) for key in parameters):
            raise RuntimeError("Calibration rollback failed: values changed concurrently") from exc
        restored = deepcopy(data)
        for key in parameters:
            if key in previous:
                restored[key] = previous[key]
            else:
                restored.pop(key, None)
        result = collection.update_one(
            {"_id": before["_id"], "data": data}, {"$set": {"data": restored}}
        )
        if result.matched_count != 1:
            raise RuntimeError("Calibration rollback failed: values changed concurrently") from exc
        raise
