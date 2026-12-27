"""Resolve Qubex qubit labels from the chip size QDash records."""

import logging
from functools import lru_cache
from typing import Any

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


def note_entries_for_label(note: dict[str, Any], label: str) -> dict[str, Any]:
    """The entries of a Qubex calibration note that belong to qubit ``label``.

    Each parameter type of the note maps a qubit label (``"Q16"``), a transition label
    (``"Q16-ef"``, ``"Q16-fh"``), or a coupling label (``"Q16-Q22"``) to its values. The
    result keeps only the qubit's own and transition entries, and drops a parameter type
    left with none.
    """
    keys = {label, f"{label}-ef", f"{label}-fh"}
    filtered: dict[str, Any] = {}
    for param_type, entries in note.items():
        if not isinstance(entries, dict):
            continue
        matching = {key: value for key, value in entries.items() if key in keys}
        if matching:
            filtered[param_type] = matching
    return filtered
