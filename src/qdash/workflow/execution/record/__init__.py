"""Execution Management Layer - Workflow session tracking.

This module manages workflow execution sessions, tracking their status,
associated tasks, and results in MongoDB.

Components
----------
ExecutionRecord
    Handle for one Execution record and its lifecycle:
    - Create new executions with metadata (tags, notes, project_id)
    - Track execution status (RUNNING -> COMPLETED/FAILED)
    - Update task results during execution
    - Persist to MongoDB (ExecutionDocument)

ExecutionState
    Low-level state transitions for executions:
    - start() - Mark as RUNNING with timestamp
    - complete() - Mark as COMPLETED
    - fail() - Mark as FAILED

ExecutionNote
    Data model for execution notes (stage results, metadata).

StageResult
    Data model for individual stage results within an execution.

Execution Lifecycle
-------------------
::

    create() --> save() --> start()
                              |
                    +---------+---------+
                    v                   v
               complete()           fail()

Usage Example
-------------
>>> from qdash.repository.initialize import initialize_repository
>>> from qdash.workflow.execution.record import ExecutionRecord
>>> initialize_repository()  # not needed with an injected repository or inside a run
>>> record = ExecutionRecord.create(
...     username="alice",
...     execution_id="20240101-001",
...     chip_id="64Qv3",
...     calib_data_path="/path/to/data",
...     name="1Q Calibration",
... )
>>> record.save()
>>> record.start()
>>> # ... run tasks ...
>>> record.complete()

MongoDB Integration
-------------------
Executions are persisted to the `executions` collection with:
- execution_id: Unique identifier
- status: RUNNING, COMPLETED, FAILED
- task_results: Nested task data by qubit/coupling
- timestamps: start_at, end_at
- metadata: tags, notes, project_id
"""

from qdash.workflow.execution.record.models import ExecutionNote, StageResult
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.record.state import ExecutionState

__all__ = [
    "ExecutionNote",
    "ExecutionRecord",
    "ExecutionState",
    "StageResult",
]
