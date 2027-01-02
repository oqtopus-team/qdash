"""Resolve Qubex qubit labels from the chip size QDash records."""

import logging
from collections.abc import Iterable
from functools import lru_cache
from typing import Any, Final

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


_NOTE_ENTRIES: Final = {
    "rabi_": ("rabi_params", ""),
    "maximum_rabi_frequency": ("rabi_params", ""),
    # Qubex scales a Rabi fit by the control amplitude it was measured with.
    "control_amplitude": ("rabi_params", ""),
    "ef_rabi_": ("rabi_params", "-ef"),
    "hpi_": ("hpi_params", ""),
    "ef_hpi_": ("hpi_params", "-ef"),
    "pi_": ("pi_params", ""),
    "ef_pi_": ("pi_params", "-ef"),
    "drag_hpi_": ("drag_hpi_params", ""),
    "drag_pi_": ("drag_pi_params", ""),
    # A classifier of two or three states has one entry, under the qubit's own label.
    "average_readout_fidelity": ("state_params", ""),
    "readout_fidelity_": ("state_params", ""),
    "average_ef_readout_fidelity": ("state_params", ""),
    "ef_readout_fidelity_": ("state_params", ""),
    "cr_": ("cr_params", ""),
    "cancel_": ("cr_params", ""),
    "rotary_amplitude": ("cr_params", ""),
    "zx_rotation_rate": ("cr_params", ""),
    "zx90_gate_time": ("cr_params", ""),
}
"""The note category a QDash parameter belongs to, by the start of its name, and the transition
its label ends with."""


def note_entries_of_parameters(names: Iterable[str], label: str) -> dict[str, dict[str, None]]:
    """The note entries that the QDash parameters ``names`` of ``label`` describe, each ``None``.

    ``label`` is a qubit's or a coupling's. An entry holds several parameters, such as the
    amplitude and the duration of a pulse, and is of no use without any one of them.
    """
    found: dict[str, dict[str, None]] = {}
    for name in names:
        for start, (category, transition) in _NOTE_ENTRIES.items():
            if name.startswith(start):
                found.setdefault(category, {})[label + transition] = None
    return found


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
