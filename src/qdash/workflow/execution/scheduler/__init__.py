"""Scheduling: which calibrations can run in parallel without a hardware conflict.

Package map
-----------
- :mod:`.one_qubit`: ``OneQubitScheduler``, box-aware stages, rounds, and MUX batches, for the
  one-qubit steps the step runtime runs (MUX-level bring-up, ``parallel_batch``,
  ``simultaneous_spectroscopy``)

``one_qubit`` reads the wiring through :mod:`qdash.workflow.planning.wiring`; the
``TargetPlanner`` registry lives in :mod:`qdash.workflow.planning.registry`. Which couplings
a two-qubit step runs is a ``TargetPlanner``'s (``qubex-cr`` for Qubex), and which a
``GenerateCRSchedule`` runs together QDash's conflict coloring (see :mod:`qdash.workflow.service._internal.pair_planning`).

Conflict types
--------------
1. **MUX conflict**: two qubits share the same MUX (multiplexer)
2. **Qubit conflict**: the same qubit appears in multiple CR pairs
3. **Box conflict**: qubits of different box types are placed in separate stages

"""

from qdash.workflow.execution.scheduler.one_qubit import (
    BOX_A,
    BOX_B,
    BOX_MIXED,
    BOX_STANDALONE,
    MuxBatchScheduleResult,
    MuxBatchStepInfo,
    OneQubitRound,
    OneQubitRoundScheduleResult,
    OneQubitScheduler,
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
