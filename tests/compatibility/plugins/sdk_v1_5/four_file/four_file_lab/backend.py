"""The ``four_file_lab`` backend: simulated qubits whose T1 follows their frequency.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.5.0; never rewrite it to fit a core change.
It implements only what ``BaseBackend`` requires (``name`` and ``connect``) and a
``disconnect`` that releases the session; every capability is left out.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendSessionConfig


class FourFileLabBackend(BaseBackend):
    """The backend QDash builds from each execution's session config."""

    name = "four_file_lab"

    def __init__(self, config: BackendSessionConfig) -> None:
        self.chip_id = config["chip_id"]
        self.connected = False

    @override
    def connect(self) -> None:
        self.connected = True

    @override
    def disconnect(self) -> None:
        self.connected = False

    @override
    def version(self) -> str:
        return "four-file-lab 0.1.0"

    def measure_t1_us(self, qid: str, qubit_frequency_ghz: float) -> float:
        """The T1 of qubit ``qid`` driven at ``qubit_frequency_ghz``, in microseconds."""
        if not self.connected:
            msg = "the four_file_lab backend is not connected"
            raise RuntimeError(msg)
        return 10.0 * qubit_frequency_ghz + float(qid)
