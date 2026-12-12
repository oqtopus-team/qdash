"""Qubit utility functions shared between API and Workflow modules."""

import re

DEFAULT_NUM_QUBITS = 64


def qid_to_label(qid: str, num_qubits: int) -> str:
    """Convert a numeric qid string to a label with dynamic zero-padding."""
    if re.fullmatch(r"\d+", qid):
        width = max(2, len(str(num_qubits)))
        return "Q" + qid.zfill(width)
    raise ValueError("Invalid qid format.")
