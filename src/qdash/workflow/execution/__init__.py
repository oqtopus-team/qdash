"""Workflow execution: run what the scheduler admits and persist the results.

This package holds the execution components of calibration workflows. Most users should
use the high-level `CalibrationSession` API instead of these components directly. It builds
on :mod:`qdash.workflow.core` (the pure scheduler) and :mod:`qdash.workflow.planning`
(spec lowering and target planning); neither of those imports it.

Architecture Overview
---------------------
Execution is organized into layers:

1. **Execution Runner** (ExecutionRunner, ExecutionConfig)
   - Runs the tasks of one Execution: backend connection, TaskRunContext
     management, Prefect task execution and result merging

2. **Task Execution** (task/)
   - TaskRunContext: The task state and the TaskRunner of a set of targets
   - TaskRunner: Task lifecycle (resolve_inputs → run → postprocess)
   - TaskState: State transitions and parameter storage
   - TaskResultProcessor: R² and fidelity validation
   - TaskHistoryRecorder: History recording to MongoDB

3. **Execution Management** (record/)
   - ExecutionRecord: One Execution's state transitions and MongoDB persistence
   - ExecutionState: Execution state transitions

4. **Scheduling** (scheduler/)
   - OneQubitScheduler: 1-qubit scheduling with Box-aware grouping, for the one-qubit
     steps the step runtime runs (MUX-level bring-up, ``parallel_batch``,
     ``simultaneous_spectroscopy``); two-qubit targets come from ``TargetPlanner`` plugins

5. **Data Persistence** (``qdash.repository``)
   - Lives outside execution in the shared ``qdash.repository`` package
   - Protocol-based abstractions with MongoDB, filesystem, and in-memory
     implementations, used by both the API and the workflow

6. **Execution session** (session.py, batch_runner.py, segment_runner.py, worker_pool.py)
   - The database-free core (``qdash.workflow.core``) schedules; the session's driver runs
     each admitted batch on the ``TaskRunner`` above, so results are persisted as every
     task run persists them, and keeps the scheduler's store in line with the calibration
     database
   - Several non-conflicting batches may run at once on a worker pool
   - ``run_segments`` runs a spec's lowered segments (``qdash.workflow.planning.graph``)
     in order, with barrier steps on the step runtime; ``run_spec`` lowers a spec with its
     steps' target plans and plans the later steps again after every barrier

7. **Barriers and run plumbing** (barriers/, settings.py, dask_cluster.py, config.py)
   - ``barriers/``: the steps the scheduler does not run itself (a MUX-level bring-up, the
     hardware modes), on the step runtime and its worker processes
   - ``settings``: the run settings and worker specs passed to worker processes;
     ``dask_cluster``: the shared Dask clusters; ``failure_reports``,
     ``task_finalization``, ``memory_logging``: what a run records and logs

8. **Backend Abstraction** (``qdash.workflow.backends``)
   - Lives outside execution, which depends only on ``BaseBackend``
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
Most users should use CalibrationSession. Direct runner usage:

>>> from qdash.workflow.execution import ExecutionRunner, ExecutionConfig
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
from qdash.workflow.execution.config import ExecutionConfig

# Execution components
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.record.state import ExecutionState
from qdash.workflow.execution.runner import ExecutionRunner

# Scheduler components
from qdash.workflow.execution.scheduler.one_qubit.plugins import (
    CheckerboardOrderingStrategy,
    DefaultOrderingStrategy,
    MuxOrderingStrategy,
    OrderingContext,
)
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

# Segment runner
from qdash.workflow.execution.segment_runner import (
    SegmentOutcome,
    SegmentRunResult,
    SpecRunResult,
    run_segments,
    run_spec,
)

# Task components
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.result_processor import (
    FidelityValidationError,
    R2ValidationError,
    TaskResultProcessor,
)
from qdash.workflow.execution.task.runner import TaskRunner
from qdash.workflow.execution.task.state import TaskState
from qdash.workflow.execution.task.types import TaskExecutionError

__all__ = [
    "BOX_A",
    "BOX_B",
    "BOX_MIXED",
    "BOX_STANDALONE",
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
    "SegmentRunResult",
    "SpecRunResult",
    "TaskExecutionError",
    "TaskHistoryRecorder",
    "TaskResultProcessor",
    "TaskRunContext",
    "TaskRunner",
    "TaskState",
    "run_segments",
    "run_spec",
]
