"""Qubex qubit label conversion helpers."""

from __future__ import annotations

import re

_QUBIT_LABEL_PATTERN = re.compile(r"^Q(\d+)$")


def _qid_to_label(qid: int, num_qubits: int) -> str:
    return f"Q{qid:0{max(2, len(str(num_qubits)))}d}"


def _label_to_qid(label: str) -> int:
    match = _QUBIT_LABEL_PATTERN.match(label)
    if match is None:
        raise ValueError(f"Invalid Qubex qubit label {label!r}.")
    return int(match.group(1))
