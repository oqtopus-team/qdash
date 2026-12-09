"""Scheduling Layer - Parallel task coordination.

This module provides schedulers for coordinating parallel calibration tasks,
avoiding hardware conflicts (MUX sharing, qubit reuse).

Components
----------
CRScheduler (2-Qubit)
    Schedules Cross-Resonance (2-qubit) calibration tasks.
    Uses graph coloring to find conflict-free parallel groups.

    Features:
    - MUX-aware conflict detection (qubits sharing a MUX cannot run together)
    - Qubit reuse detection (qubit in multiple pairs cannot run together)
    - Multiple coloring strategies (largest_first, smallest_last, saturation)
    - Design-based direction inference from chip topology

CRScheduleResult
    Result of CR scheduling containing grouped pairs and metadata.

OneQubitScheduler (1-Qubit)
    Schedules 1-qubit calibration tasks with Box-aware grouping.

    Features:
    - Box classification (BOX_A, BOX_B, BOX_MIXED, BOX_STANDALONE)
    - Rounds for the parallel_by_round execution mode
    - Pluggable ordering strategies

OneQubitScheduleResult
    Result of 1-qubit scheduling with stage information.

OneQubitRoundScheduleResult
    Rounds of the parallel_by_round execution mode (OneQubitRound entries).

Scheduler plugins
-----------------
The ``qdash.schedulers`` registry (``registry.py``) resolves a plugin that plans rounds
from a backend's hardware-neutral ``WiringIR``: an explicit plugin name, then the
backend's default plugin, then the generic ``ResourceConflictOneQubitScheduler`` or
``ResourceConflictTwoQubitScheduler`` from ``qdash.plugin_sdk``. ``load_backend_wiring_ir``
builds the ``WiringIR`` a plugin plans from.

Conflict Types
--------------
1. **MUX Conflict**: Two qubits share the same MUX (multiplexer)
2. **Qubit Conflict**: Same qubit appears in multiple CR pairs
3. **Box Conflict**: Qubits of different box types are placed in separate stages

Scheduling Example
------------------
>>> from qdash.workflow.engine.scheduler import CRScheduler
>>> scheduler = CRScheduler(
...     username="alice",
...     chip_id="64Qv3",
... )
>>> result = scheduler.generate(
...     candidate_qubits=["0", "1", "2", "3"],
... )
>>> for group in result.groups:
...     print(f"Parallel group: {group}")

Box Constants
-------------
BOX_A : str
    Identifier for Box A hardware group.
BOX_B : str
    Identifier for Box B hardware group.
BOX_MIXED : str
    Identifier for mixed Box A/B configuration.
BOX_STANDALONE : str
    Identifier for qubits outside every MUX (run one at a time).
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
from qdash.workflow.engine.scheduler.cr_scheduler import CRScheduler, CRScheduleResult
from qdash.workflow.engine.scheduler.one_qubit_scheduler import OneQubitScheduler
from qdash.workflow.engine.scheduler.one_qubit_types import (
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
