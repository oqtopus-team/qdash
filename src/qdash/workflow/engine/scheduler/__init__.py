"""Scheduling: which calibrations can run in parallel without a hardware conflict.

Package map
-----------
- :mod:`.one_qubit`: ``OneQubitScheduler``, box-aware stages, rounds, and MUX batches
- :mod:`.cr`: ``CRScheduler``, conflict-free groups of two-qubit (Cross-Resonance) pairs, and
  its filter and strategy plugins
- :mod:`.registry`: resolves the scheduler plugin that plans rounds from a backend's
  hardware-neutral ``WiringIR``: an explicit plugin name, then the backend's default, then the
  generic ``ResourceConflict*`` scheduler of ``qdash.plugin_sdk``
- :mod:`.wiring`: loads the wiring configuration both schedulers read, and builds the
  ``WiringIR`` a plugin plans from

``one_qubit`` and ``cr`` build on ``wiring``. ``one_qubit`` also uses the MUX mapping of
``cr.utils``; ``cr`` never imports ``one_qubit``.

Conflict types
--------------
1. **MUX conflict**: two qubits share the same MUX (multiplexer)
2. **Qubit conflict**: the same qubit appears in multiple CR pairs
3. **Box conflict**: qubits of different box types are placed in separate stages

Example
-------
>>> from qdash.workflow.engine.scheduler import CRScheduler
>>> scheduler = CRScheduler(username="alice", chip_id="64Qv3")
>>> result = scheduler.generate(candidate_qubits=["0", "1", "2", "3"])
>>> for group in result.parallel_groups:
...     print(f"Parallel group: {group}")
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
from qdash.workflow.engine.scheduler.cr import CRScheduler, CRScheduleResult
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
    "CRScheduleResult",
    # CR Scheduler (2-qubit)
    "CRScheduler",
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
