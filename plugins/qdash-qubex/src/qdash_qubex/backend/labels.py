"""Resolve Qubex qubit labels from the chip size QDash records."""

import logging
from functools import lru_cache

from qdash.plugin_sdk import get_services
from qdash.plugin_sdk.qubit import DEFAULT_NUM_QUBITS, qid_to_label

logger = logging.getLogger(__name__)


@lru_cache(maxsize=128)
def _get_chip_size(project_id: str, chip_id: str) -> int:
    """Get chip size from QDash's services with caching."""
    size = get_services().chip_size(project_id=project_id, chip_id=chip_id)
    if size is None:
        logger.warning(
            "Chip not found for project=%s, chip=%s, defaulting to %d qubits",
            project_id,
            chip_id,
            DEFAULT_NUM_QUBITS,
        )
        return DEFAULT_NUM_QUBITS
    return size


def qid_to_label_from_chip(qid: str, *, project_id: str, chip_id: str) -> str:
    """Convert a numeric qid string to a label, resolving chip size from DB."""
    num_qubits = _get_chip_size(project_id, chip_id)

    if "-" in qid:
        return "-".join(qid_to_label(q, num_qubits) for q in qid.split("-"))
    return qid_to_label(qid, num_qubits)
