"""Providers of the repositories shared by the API services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.repository import (
    MongoActivityRepository,
    MongoBackendRepository,
    MongoCalibrationNoteRepository,
    MongoChipRepository,
    MongoCooldownRepository,
    MongoCooldownWiringEventRepository,
    MongoCouplingCalibrationRepository,
    MongoCryostatRepository,
    MongoDashboardRepository,
    MongoExecutionCounterRepository,
    MongoExecutionHistoryRepository,
    MongoExecutionLockRepository,
    MongoFlowRepository,
    MongoMetricScriptRepository,
    MongoParameterVersionRepository,
    MongoProjectMembershipRepository,
    MongoProjectRepository,
    MongoProvenanceRelationRepository,
    MongoQubitCalibrationRepository,
    MongoTagRepository,
    MongoTaskDefinitionRepository,
    MongoTaskResultHistoryRepository,
    MongoUserRepository,
)
from qdash.repository.calibration_state import MongoCalibrationStateStore


@cached_dependency_provider
def get_chip_repository() -> MongoChipRepository:
    """Get the chip repository instance.

    Returns
    -------
    MongoChipRepository
        The chip repository

    """
    return MongoChipRepository()


@cached_dependency_provider
def get_execution_counter_repository() -> MongoExecutionCounterRepository:
    """Get the execution counter repository instance.

    Returns
    -------
    MongoExecutionCounterRepository
        The execution counter repository

    """
    return MongoExecutionCounterRepository()


@cached_dependency_provider
def get_task_result_repository() -> MongoTaskResultHistoryRepository:
    """Get the task result history repository instance.

    Returns
    -------
    MongoTaskResultHistoryRepository
        The task result history repository

    """
    return MongoTaskResultHistoryRepository()


@cached_dependency_provider
def get_execution_history_repository() -> MongoExecutionHistoryRepository:
    """Get the execution history repository instance.

    Returns
    -------
    MongoExecutionHistoryRepository
        The execution history repository

    """
    return MongoExecutionHistoryRepository()


@cached_dependency_provider
def get_execution_lock_repository() -> MongoExecutionLockRepository:
    """Get the execution lock repository instance.

    Returns
    -------
    MongoExecutionLockRepository
        The execution lock repository

    """
    return MongoExecutionLockRepository()


@cached_dependency_provider
def get_calibration_note_repository() -> MongoCalibrationNoteRepository:
    """Get the calibration note repository instance.

    Returns
    -------
    MongoCalibrationNoteRepository
        The calibration note repository

    """
    return MongoCalibrationNoteRepository()


@cached_dependency_provider
def get_tag_repository() -> MongoTagRepository:
    """Get the tag repository instance."""
    return MongoTagRepository()


@cached_dependency_provider
def get_backend_repository() -> MongoBackendRepository:
    """Get the backend repository instance."""
    return MongoBackendRepository()


@cached_dependency_provider
def get_task_definition_repository() -> MongoTaskDefinitionRepository:
    """Get the task definition repository instance."""
    return MongoTaskDefinitionRepository()


@cached_dependency_provider
def get_qubit_calibration_repository() -> MongoQubitCalibrationRepository:
    """Get the qubit calibration repository instance."""
    return MongoQubitCalibrationRepository()


@cached_dependency_provider
def get_coupling_calibration_repository() -> MongoCouplingCalibrationRepository:
    """Get the coupling calibration repository instance."""
    return MongoCouplingCalibrationRepository()


@cached_dependency_provider
def get_calibration_state_store() -> MongoCalibrationStateStore:
    """Get the store every API writer of current calibration parameters goes through."""
    return MongoCalibrationStateStore()


@cached_dependency_provider
def get_parameter_version_repository() -> MongoParameterVersionRepository:
    """Get the parameter version repository instance."""
    return MongoParameterVersionRepository()


@cached_dependency_provider
def get_provenance_relation_repository() -> MongoProvenanceRelationRepository:
    """Get the provenance relation repository instance."""
    return MongoProvenanceRelationRepository()


@cached_dependency_provider
def get_activity_repository() -> MongoActivityRepository:
    """Get the provenance activity repository instance."""
    return MongoActivityRepository()


@cached_dependency_provider
def get_cryostat_repository() -> MongoCryostatRepository:
    """Get the cryostat repository instance."""
    return MongoCryostatRepository()


@cached_dependency_provider
def get_dashboard_repository() -> MongoDashboardRepository:
    """Get the dashboard repository instance."""
    return MongoDashboardRepository()


@cached_dependency_provider
def get_metric_script_repository() -> MongoMetricScriptRepository:
    """Get the metric script repository instance."""
    return MongoMetricScriptRepository()


@cached_dependency_provider
def get_cooldown_repository() -> MongoCooldownRepository:
    """Get the cool-down repository instance."""
    return MongoCooldownRepository()


@cached_dependency_provider
def get_cooldown_wiring_event_repository() -> MongoCooldownWiringEventRepository:
    """Get the cool-down wiring event repository instance."""
    return MongoCooldownWiringEventRepository()


@cached_dependency_provider
def get_user_repository() -> MongoUserRepository:
    """Get the user repository instance."""
    return MongoUserRepository()


@cached_dependency_provider
def get_project_repository() -> MongoProjectRepository:
    """Get the project repository instance."""
    return MongoProjectRepository()


@cached_dependency_provider
def get_membership_repository() -> MongoProjectMembershipRepository:
    """Get the project membership repository instance."""
    return MongoProjectMembershipRepository()


@cached_dependency_provider
def get_flow_repository() -> MongoFlowRepository:
    """Get the flow repository instance."""
    return MongoFlowRepository()
