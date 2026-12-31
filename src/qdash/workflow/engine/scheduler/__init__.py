"""Scheduling: which calibrations can run in parallel without a hardware conflict.

Package map
-----------
- :mod:`.one_qubit`: ``OneQubitScheduler``, box-aware stages, rounds, and MUX batches, for the
  one-qubit steps the step runtime runs (MUX-level bring-up, ``parallel_batch``,
  ``simultaneous_spectroscopy``)
- :mod:`.registry`: resolves the scheduler plugin that plans rounds from a backend's
  hardware-neutral ``WiringIR`` (an explicit plugin name, then the backend's default, then the
  generic ``ResourceConflict*`` scheduler of ``qdash.plugin_sdk``), and the
  ``TargetPlanner`` that selects a Workflow Core V2 step's targets
- :mod:`.wiring`: loads the wiring configuration the schedulers read, and builds the
  ``WiringIR`` a plugin plans from

``one_qubit`` builds on ``wiring``. Which couplings a two-qubit step runs is a
``TargetPlanner``'s (``qubex-cr`` for Qubex), and which run together the two-qubit scheduler
plugin's (see :mod:`qdash.workflow.service._internal.pair_planning`).

Conflict types
--------------
1. **MUX conflict**: two qubits share the same MUX (multiplexer)
2. **Qubit conflict**: the same qubit appears in multiple CR pairs
3. **Box conflict**: qubits of different box types are placed in separate stages

"""

from qdash.plugin_sdk import (
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
    WiringIR,
)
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
    available_scheduler_plugins,
    get_scheduler_plugin,
    register_scheduler_plugin,
    resolve_one_qubit_scheduler_plugin,
    resolve_two_qubit_scheduler_plugin,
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
    "OneQubitScheduleInput",
    "OneQubitScheduleResult",
    # 1-Qubit Scheduler
    "OneQubitScheduler",
    "OneQubitSchedulerPlugin",
    "OneQubitStageInfo",
    "ResourceConflictOneQubitScheduler",
    "ResourceConflictTwoQubitScheduler",
    "SchedulePlan",
    "SchedulerRegistrationError",
    "TwoQubitScheduleInput",
    "TwoQubitSchedulerPlugin",
    "WiringIR",
    "available_scheduler_plugins",
    "get_scheduler_plugin",
    "load_backend_wiring_ir",
    "register_scheduler_plugin",
    "resolve_one_qubit_scheduler_plugin",
    "resolve_two_qubit_scheduler_plugin",
]
