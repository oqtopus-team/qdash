"""Repository layer protocols for QDash.

This package defines abstract interfaces (protocols) for data access operations
used by both API and workflow components.

The protocols follow the Repository pattern, providing:
- Abstraction over data storage (MongoDB, in-memory, etc.)
- Testability through dependency injection
- Clear separation between domain logic and data access

Import protocols from this package; the submodule layout is an internal detail.
"""

from qdash.repository.protocols.agent import AgentContextRepository
from qdash.repository.protocols.calibration import (
    CalibDataSaver,
    CalibrationNoteRepository,
    CouplingCalibrationRepository,
    NetCDFArtifact,
    QubitCalibrationRepository,
)
from qdash.repository.protocols.chip import ChipHistoryRepository, ChipRepository
from qdash.repository.protocols.execution import (
    ExecutionCounterRepository,
    ExecutionLockRepository,
    ExecutionRepository,
)
from qdash.repository.protocols.task import TaskRepository
from qdash.repository.protocols.task_result_history import TaskResultHistoryRepository
from qdash.repository.protocols.user import UserRepository

__all__ = [
    "AgentContextRepository",
    "CalibDataSaver",
    "CalibrationNoteRepository",
    "ChipHistoryRepository",
    "ChipRepository",
    "CouplingCalibrationRepository",
    "ExecutionCounterRepository",
    "ExecutionLockRepository",
    "ExecutionRepository",
    "NetCDFArtifact",
    "QubitCalibrationRepository",
    "TaskRepository",
    "TaskResultHistoryRepository",
    "UserRepository",
]
