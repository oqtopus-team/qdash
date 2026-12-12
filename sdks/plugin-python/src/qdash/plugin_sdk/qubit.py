"""Qubit ID and label helpers shared by QDash and its backend plugins."""

from __future__ import annotations

import re
from typing import Final, cast

__all__ = [
    "DEFAULT_NUM_QUBITS",
    "MuxMappingError",
    "canonical_qid",
    "normalize_qid",
    "qid_number",
    "qid_to_label",
    "resolve_qid",
]

DEFAULT_NUM_QUBITS: Final = 64
"""Chip size assumed when a chip does not record its qubit count."""


class MuxMappingError(ValueError):
    """MUX membership cannot be resolved, or a target is outside it."""


def qid_to_label(qid: str, num_qubits: int) -> str:
    """Convert a numeric qid string to a label with dynamic zero-padding.

    Raises:
        ValueError: If ``qid`` is not a decimal number.
    """
    if re.fullmatch(r"\d+", qid):
        width = max(2, len(str(num_qubits)))
        return "Q" + qid.zfill(width)
    raise ValueError("Invalid qid format.")


def qid_number(qid: str | int) -> int:
    """Return the integer qubit index of ``qid`` (``"7"``, ``"Q07"`` or ``7``).

    Raises:
        MuxMappingError: If ``qid`` is not a qubit ID.
    """
    if isinstance(qid, int):
        if qid < 0:
            raise MuxMappingError(f"Invalid qubit ID: {qid}")
        return qid
    match = re.fullmatch(r"[A-Za-z]*0*(\d+)", str(qid).strip())
    if match is None:
        raise MuxMappingError(f"Invalid qubit ID: {qid!r}")
    return int(match.group(1))


def normalize_qid(qid: str | int) -> str:
    """Canonical string form of a qubit ID: ``"Q07"``, ``"7"`` and ``7`` become ``"7"``.

    Raises:
        MuxMappingError: If ``qid`` is not a qubit ID.
    """
    return str(qid_number(qid))


def canonical_qid(qid: str | int) -> str:
    """:func:`normalize_qid`, or ``str(qid)`` when it is not a qubit ID.

    Use it to compare user-supplied IDs, such as exclusions, that may also hold
    values no mapping knows.
    """
    try:
        return normalize_qid(qid)
    except MuxMappingError:
        return str(qid)


def resolve_qid(task_qid: str, qid_role: str) -> str:
    """Resolve qid_role to actual qid.

    For 2-qubit tasks, the task_qid is typically in the format "0-1",
    where the first qubit is the control and the second is the target.

    Parameters
    ----------
    task_qid : str
        The task's qid (e.g., "0" for 1-qubit, "0-1" for 2-qubit/coupling)
    qid_role : str
        The role to resolve:
        - "" or "self": Return task_qid as-is
        - "control": Return control qubit's qid
        - "target": Return target qubit's qid
        - "coupling": Return task_qid as-is (coupling ID)

    Returns
    -------
    str
        The resolved qid

    Examples
    --------
    >>> resolve_qid("0", "")
    "0"
    >>> resolve_qid("0-1", "control")
    "0"
    >>> resolve_qid("0-1", "target")
    "1"
    >>> resolve_qid("0-1", "coupling")
    "0-1"

    """
    if qid_role in ("", "self", "coupling"):
        return task_qid

    # Try to parse as 2-qubit format: "0-1"
    match = re.match(r"^(\d+)-(\d+)$", task_qid)
    if match:
        control, target = cast("tuple[str, str]", match.groups())
        if qid_role == "control":
            return control
        if qid_role == "target":
            return target

    # Fallback: return as-is
    return task_qid
