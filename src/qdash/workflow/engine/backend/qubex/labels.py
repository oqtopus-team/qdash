"""Resolve Qubex qubit labels from the chip size recorded in the database."""

import logging
from functools import lru_cache

from qdash.common.domain.qubit import DEFAULT_NUM_QUBITS, qid_to_label
from qdash.repository import MongoChipRepository

logger = logging.getLogger(__name__)


@lru_cache(maxsize=128)
def _get_chip_size(project_id: str, chip_id: str) -> int:
    """Get chip size from DB with caching."""
    chip_repo = MongoChipRepository()
    chip = chip_repo.find_by_id(project_id=project_id, chip_id=chip_id)
    if chip is None:
        logger.warning(
            "Chip not found for project=%s, chip=%s, defaulting to %d qubits",
            project_id,
            chip_id,
            DEFAULT_NUM_QUBITS,
        )
        return DEFAULT_NUM_QUBITS
    return chip.size


def qid_to_label_from_chip(qid: str, *, project_id: str, chip_id: str) -> str:
    """Convert a numeric qid string to a label, resolving chip size from DB."""
    num_qubits = _get_chip_size(project_id, chip_id)

    if "-" in qid:
        return "-".join(qid_to_label(q, num_qubits) for q in qid.split("-"))
    return qid_to_label(qid, num_qubits)
