"""Repository layer for QDash.

This module provides data access abstractions for both API and workflow components.
"""

# MongoDB implementations
from qdash.repository.agent_context import MongoAgentContextRepository
from qdash.repository.backend import MongoBackendRepository
from qdash.repository.calibration_note import MongoCalibrationNoteRepository
from qdash.repository.chip import MongoChipRepository
from qdash.repository.chip_admin import MongoChipAdminRepository
from qdash.repository.chip_history import MongoChipHistoryRepository
from qdash.repository.chip_topology import MongoChipTopologyRepository
from qdash.repository.cooldown import MongoCooldownRepository
from qdash.repository.cooldown_wiring_event import MongoCooldownWiringEventRepository
from qdash.repository.coupling import MongoCouplingCalibrationRepository
from qdash.repository.cryostat import MongoCryostatRepository
from qdash.repository.dashboard import MongoDashboardRepository
from qdash.repository.execution import MongoExecutionRepository
from qdash.repository.execution_counter import MongoExecutionCounterRepository
from qdash.repository.execution_finalizer import finalize_executions_by_flow_run_id
from qdash.repository.execution_history import MongoExecutionHistoryRepository
from qdash.repository.execution_id import generate_execution_id
from qdash.repository.execution_lock import MongoExecutionLockRepository

# Filesystem implementations
from qdash.repository.filesystem import FilesystemCalibDataSaver
from qdash.repository.flow import MongoFlowRepository
from qdash.repository.metric_script import MongoMetricScriptRepository
from qdash.repository.note_event import MongoNoteEventRepository
from qdash.repository.project import MongoProjectRepository
from qdash.repository.project_membership import MongoProjectMembershipRepository
from qdash.repository.protocols import (
    AgentContextRepository,
    CalibDataSaver,
    CalibrationNoteRepository,
    ChipHistoryRepository,
    ChipRepository,
    CouplingCalibrationRepository,
    ExecutionCounterRepository,
    ExecutionLockRepository,
    ExecutionRepository,
    NetCDFArtifact,
    QubitCalibrationRepository,
    TaskRepository,
    TaskResultHistoryRepository,
    UserRepository,
)

# Provenance implementations
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
)
from qdash.repository.qubit import MongoQubitCalibrationRepository
from qdash.repository.tag import MongoTagRepository
from qdash.repository.task import MongoTaskRepository
from qdash.repository.task_definition import MongoTaskDefinitionRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.repository.task_result_record import MongoTaskResultRecordRepository
from qdash.repository.user import MongoUserRepository
from qdash.repository.user_avatar import MongoUserAvatarRepository
from qdash.repository.user_task import MongoUserTaskRepository

__all__ = [
    # Protocols
    "AgentContextRepository",
    "CalibDataSaver",
    "CalibrationNoteRepository",
    "ChipHistoryRepository",
    "ChipRepository",
    "CouplingCalibrationRepository",
    "ExecutionCounterRepository",
    "ExecutionLockRepository",
    "ExecutionRepository",
    # Filesystem implementations
    "FilesystemCalibDataSaver",
    # Provenance implementations
    "MongoActivityRepository",
    # MongoDB implementations
    "MongoAgentContextRepository",
    "MongoBackendRepository",
    "MongoCalibrationNoteRepository",
    "MongoChipAdminRepository",
    "MongoChipHistoryRepository",
    "MongoChipRepository",
    "MongoChipTopologyRepository",
    "MongoCooldownRepository",
    "MongoCooldownWiringEventRepository",
    "MongoCouplingCalibrationRepository",
    "MongoCryostatRepository",
    "MongoDashboardRepository",
    "MongoExecutionCounterRepository",
    "MongoExecutionHistoryRepository",
    "MongoExecutionLockRepository",
    "MongoExecutionRepository",
    "MongoFlowRepository",
    "MongoMetricScriptRepository",
    "MongoNoteEventRepository",
    "MongoParameterVersionRepository",
    "MongoProjectMembershipRepository",
    "MongoProjectRepository",
    "MongoProvenanceRelationRepository",
    "MongoQubitCalibrationRepository",
    "MongoTagRepository",
    "MongoTaskDefinitionRepository",
    "MongoTaskRepository",
    "MongoTaskResultHistoryRepository",
    "MongoTaskResultRecordRepository",
    "MongoUserAvatarRepository",
    "MongoUserRepository",
    "MongoUserTaskRepository",
    "NetCDFArtifact",
    "QubitCalibrationRepository",
    "TaskRepository",
    "TaskResultHistoryRepository",
    "UserRepository",
    # Module-level functions
    "finalize_executions_by_flow_run_id",
    "generate_execution_id",
]
