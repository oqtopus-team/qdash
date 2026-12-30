"""Workflow Engine - Core infrastructure for calibration workflow execution.

This module provides the internal engine components for calibration workflows.
Most users should use the high-level `CalibrationSession` API instead of these components directly.

Architecture Overview
---------------------
The engine is organized into layers:

1. **Execution Runner** (ExecutionRunner, ExecutionConfig)
   - Runs the tasks of one Execution: backend connection, TaskRunContext
     management, Prefect task execution and result merging

2. **Task Execution** (task/)
   - TaskRunContext: The task state and the TaskRunner of a set of targets
   - TaskRunner: Task lifecycle (resolve_inputs → run → postprocess)
   - TaskState: State transitions and parameter storage
   - TaskResultProcessor: R² and fidelity validation
   - TaskHistoryRecorder: History recording to MongoDB

3. **Execution Management** (execution/)
   - ExecutionRecord: One Execution's state transitions and MongoDB persistence
   - ExecutionState: Execution state transitions

4. **Scheduling** (scheduler/)
   - CRScheduler: 2-qubit (Cross-Resonance) scheduling with graph coloring
   - OneQubitScheduler: 1-qubit scheduling with Box-aware grouping

5. **Data Persistence** (``qdash.repository``)
   - Lives outside the engine in the shared ``qdash.repository`` package
   - Protocol-based abstractions with MongoDB, filesystem, and in-memory
     implementations, used by both the API and the workflow

6. **Workflow Core V2 driver** (v2_bridge.py, v2_graph.py, v2_runner.py, worker_pool.py)
   - The database-free V2 core (``qdash.workflow.v2``) schedules; the driver runs each
     admitted batch on the V1 ``TaskRunner`` above, so results are persisted exactly as in
     V1, and keeps the scheduler's store in line with the calibration database
   - Several non-conflicting batches may run at once on a worker pool
   - ``run_segments`` runs a spec's lowered segments in order, with barrier steps on the
     step runtime; ``run_spec`` lowers a spec with its steps' target plans and plans the
     later steps again after every barrier

7. **Backend Abstraction** (``qdash.workflow.backends``)
   - Lives outside the engine; the engine depends only on ``BaseBackend``
     and the backend factory
   - QubexBackend (real hardware) and QubexEmulatorBackend (simulation) load
     through ``qdash.plugins`` plugins, like custom backends

Component Relationships
-----------------------
::

    CalibrationSession (high-level API)
           │
           ▼
    CalibrationRuntime (service layer)
           │
           ▼
    ExecutionRunner
           │
    ┌──────┼──────┐
    ▼      ▼      ▼
TaskRun  Exec   Backend
Context  Record
           │
           ▼
    TaskRunner
           │
    ┌──────┼──────┬──────┐
    ▼      ▼      ▼      ▼
  Task   Result History Data
  State  Processor Recorder Saver

Usage Example
-------------
Most users should use CalibrationSession. Direct engine usage:

>>> from qdash.workflow.engine import ExecutionRunner, ExecutionConfig
>>> config = ExecutionConfig(
...     username="alice",
...     project_id="proj-1",
...     chip_id="64Qv3",
...     qids=["0", "1"],
...     execution_id="20240101-001",
... )
>>> runner = ExecutionRunner(config)
>>> runner.initialize()
>>> result = runner.run_task("CheckRabi", qid="0")

See Also
--------
- docs/src/content/docs/developer-guide/workflow/engine-architecture.mdx for detailed architecture
- qdash.workflow.CalibrationSession for the high-level API
"""

# Execution runner components
from qdash.workflow.engine.config import ExecutionConfig

# Execution components
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.execution.state import ExecutionState
from qdash.workflow.engine.runner import ExecutionRunner

# Scheduler components
from qdash.workflow.engine.scheduler.cr.scheduler import CRScheduler, CRScheduleResult
from qdash.workflow.engine.scheduler.one_qubit.plugins import (
    CheckerboardOrderingStrategy,
    DefaultOrderingStrategy,
    MuxOrderingStrategy,
    OrderingContext,
)
from qdash.workflow.engine.scheduler.one_qubit.scheduler import OneQubitScheduler
from qdash.workflow.engine.scheduler.one_qubit.types import (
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

# Task components
from qdash.workflow.engine.task.context import TaskRunContext
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.results.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.engine.task.runner import TaskRunner
from qdash.workflow.engine.task.state import TaskState
from qdash.workflow.engine.task.types import TaskExecutionError

# Workflow Core V2 segment runner
from qdash.workflow.engine.v2_runner import (
    SegmentOutcome,
    V2SegmentRunResult,
    V2SpecRunResult,
    run_segments,
    run_spec,
)

__all__ = [
    "BOX_A",
    "BOX_B",
    "BOX_MIXED",
    "BOX_STANDALONE",
    "CRScheduleResult",
    "CRScheduler",
    "CheckerboardOrderingStrategy",
    "DefaultOrderingStrategy",
    "ExecutionConfig",
    "ExecutionRecord",
    "ExecutionRunner",
    "ExecutionState",
    "FidelityValidationError",
    "MuxBatchScheduleResult",
    "MuxBatchStepInfo",
    "MuxOrderingStrategy",
    "OneQubitRound",
    "OneQubitRoundScheduleResult",
    "OneQubitScheduleResult",
    "OneQubitScheduler",
    "OneQubitStageInfo",
    "OrderingContext",
    "R2ValidationError",
    "SegmentOutcome",
    "TaskExecutionError",
    "TaskHistoryRecorder",
    "TaskResultProcessor",
    "TaskRunContext",
    "TaskRunner",
    "TaskState",
    "V2SegmentRunResult",
    "V2SpecRunResult",
    "run_segments",
    "run_spec",
]
