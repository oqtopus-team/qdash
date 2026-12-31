"""Scheduling of one-qubit calibrations.

- :mod:`.scheduler`: ``OneQubitScheduler``, which orders qubits into stages, rounds, or batches
- :mod:`.targets`: validation of the target qubits, and what the wiring says about them
- :mod:`.grouping`: pure functions that group MUXes and qubits by box and controller module
- :mod:`.plugins`: the ordering strategies of qubits within a MUX
- :mod:`.types`: the box constants and schedule results
"""

from qdash.workflow.execution.scheduler.one_qubit.scheduler import OneQubitScheduler
from qdash.workflow.execution.scheduler.one_qubit.types import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
    OneQubitRound,
    OneQubitRoundScheduleResult,
    OneQubitScheduleResult,
    OneQubitStageInfo,
)

__all__ = [
    "BOX_A",
    "BOX_B",
    "BOX_MIXED",
    "BOX_STANDALONE",
    "MuxBatchScheduleResult",
    "MuxBatchStepInfo",
    "OneQubitRound",
    "OneQubitRoundScheduleResult",
    "OneQubitScheduleResult",
    "OneQubitScheduler",
    "OneQubitStageInfo",
]
