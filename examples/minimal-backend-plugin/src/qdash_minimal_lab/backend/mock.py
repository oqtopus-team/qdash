"""The in-memory controller the ``minimal_lab`` backend drives at a ``mock://`` address."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash_minimal_lab.backend.experiment import ExperimentRequest


class MockController:
    """Synthetic qubits with fixed parameters, so every measurement is deterministic."""

    def t1_us(self, qid: str) -> float:
        """The energy relaxation time of qubit ``qid`` in μs."""
        return 40.0 + 5.0 * (int(qid) if qid.isdigit() else 0)

    def run(self, request: ExperimentRequest) -> list[float]:
        """Simulate ``request``; the mock knows only the ``t1`` experiment.

        Raises:
            NotImplementedError: For any other experiment.
        """
        if request.experiment == "t1":
            return self.t1_decay(request.qid, request.sweep, shots=request.shots)
        raise NotImplementedError(f"The mock controller cannot run {request.experiment!r}")

    def t1_decay(self, qid: str, delays_us: Sequence[float], *, shots: int) -> list[float]:
        """Excited population after each delay, with a small deterministic ripple."""
        t1 = self.t1_us(qid)
        ripple = 0.02 / math.sqrt(shots)
        return [
            0.05 + 0.9 * math.exp(-delay / t1) + ripple * math.sin(3.0 * index)
            for index, delay in enumerate(delays_us)
        ]

    def close(self) -> None:
        """Nothing to disconnect."""
