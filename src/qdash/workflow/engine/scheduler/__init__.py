"""Scheduling: which calibrations can run in parallel without a hardware conflict.

Package map
-----------
- :mod:`.one_qubit`: ``OneQubitScheduler``, box-aware stages, rounds, and MUX batches, for the
  one-qubit steps the step runtime runs (MUX-level bring-up, ``parallel_batch``,
  ``simultaneous_spectroscopy``)
- :mod:`.registry`: resolves the ``TargetPlanner`` that selects a Workflow Core V2 step's
  targets (the one a step names, then the backend's default, then ``identity``)
- :mod:`.wiring`: loads the wiring configuration the schedulers read, and builds the
  ``WiringIR`` a plugin plans from

``one_qubit`` builds on ``wiring``. Which couplings a two-qubit step runs is a
``TargetPlanner``'s (``qubex-cr`` for Qubex), and which a ``GenerateCRSchedule`` runs together
QDash's conflict coloring (see :mod:`qdash.workflow.service._internal.pair_planning`).

Conflict types
--------------
1. **MUX conflict**: two qubits share the same MUX (multiplexer)
2. **Qubit conflict**: the same qubit appears in multiple CR pairs
3. **Box conflict**: qubits of different box types are placed in separate stages

"""

from qdash.plugin_sdk import WiringIR
from qdash.workflow.engine.scheduler.one_qubit import (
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
from qdash.workflow.engine.scheduler.registry import (
    SchedulerRegistrationError,
    get_target_planner,
    list_target_planners,
    register_target_planner,
    resolve_target_planner,
)
from qdash.workflow.engine.scheduler.wiring import load_backend_wiring_ir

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
    # 1-Qubit Scheduler
    "OneQubitScheduler",
    "OneQubitStageInfo",
    "SchedulerRegistrationError",
    "WiringIR",
    "get_target_planner",
    "list_target_planners",
    "load_backend_wiring_ir",
    "register_target_planner",
    "resolve_target_planner",
]
