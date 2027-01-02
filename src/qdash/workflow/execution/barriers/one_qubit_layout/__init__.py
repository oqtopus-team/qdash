"""The hardware layout of the one-qubit steps that run as barriers (``parallel_batch``,
``simultaneous_spectroscopy``): which of their qubits and MUXes may run together.

The scheduler of every other step is :mod:`qdash.workflow.core.scheduler`. The wiring is read
through :mod:`qdash.workflow.planning.wiring`.

- :mod:`.scheduler`: ``OneQubitScheduler``, which groups qubits into stages, chunks, or batches
- :mod:`.targets`: validation of the target qubits, and what the wiring says about them
- :mod:`.grouping`: pure functions that group MUXes and qubits by box and controller module
- :mod:`.plugins`: the reference orders (local slot, checkerboard) of qubits across MUXes
- :mod:`.types`: the box constants and schedule results
"""

from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
)

__all__ = [
    "BOX_A",
    "BOX_B",
    "BOX_MIXED",
    "BOX_STANDALONE",
    "MuxBatchScheduleResult",
    "MuxBatchStepInfo",
    "OneQubitScheduler",
]
