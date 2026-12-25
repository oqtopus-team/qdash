"""Dependency injection configuration for QDash API.

This module provides FastAPI dependency functions for injecting
repositories and services into route handlers.
"""

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, Query

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo
    from qdash.api.services.calibration_pipeline_plan_service import PipelinePlanService
    from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService
    from qdash.api.services.calibration_session.audit import CalibrationSessionAuditService
    from qdash.api.services.calibration_session.service import CalibrationSessionService
    from qdash.api.services.flow import FlowService
    from qdash.api.services.flow_schedule_service import FlowScheduleService

from qdash.agent.runtime import AgentRuntime
from qdash.api.dependencies.cache import (
    cached_dependency_provider,
)
from qdash.api.dependencies.cache import (
    clear_dependency_caches as _clear_dependency_caches,
)
from qdash.api.services.admin_execution_lock_service import AdminExecutionLockService
from qdash.api.services.admin_service import AdminService
from qdash.api.services.agent.chat.service import AgentChatSessionService
from qdash.api.services.agent.chat.share_service import AgentChatShareService
from qdash.api.services.agent.evaluation import EvaluationService
from qdash.api.services.agent.intervention import (
    AgentInterventionForumService,
    AgentInterventionService,
)
from qdash.api.services.agent.investigation_service import AgentInvestigationService
from qdash.api.services.agent.session.audit import AgentSessionAuditService
from qdash.api.services.agent.session.service import AgentSessionService
from qdash.api.services.agent.triage.execution_service import ExecutionTriageService
from qdash.api.services.agent.triage.run_service import RunTriageService
from qdash.api.services.auth_service import AuthService
from qdash.api.services.backend_service import BackendService
from qdash.api.services.calibration_service import CalibrationService
from qdash.api.services.chip import ChipConfigSetup, ChipService
from qdash.api.services.config_service import ConfigService
from qdash.api.services.cooldown_service import CooldownService
from qdash.api.services.cooldown_wiring_event_service import CooldownWiringEventService
from qdash.api.services.cryostat_service import CryostatService
from qdash.api.services.dashboard_bundle import DashboardBundleService
from qdash.api.services.dashboard_service import DashboardService
from qdash.api.services.device_topology_service import DeviceTopologyService
from qdash.api.services.execution import ExecutionService
from qdash.api.services.execution_group_service import ExecutionGroupService
from qdash.api.services.file_service import FileService
from qdash.api.services.forum import ForumService
from qdash.api.services.knowledge_draft_service import KnowledgeDraftStore
from qdash.api.services.manual_update_service import ManualUpdateService
from qdash.api.services.metric_script_service import MetricScriptService
from qdash.api.services.metrics_service import MetricsService
from qdash.api.services.note import NoteService
from qdash.api.services.notification_service import NotificationService
from qdash.api.services.project_import import ProjectImportService
from qdash.api.services.project_service import ProjectService
from qdash.api.services.provenance import ProvenanceService
from qdash.api.services.reanalysis import ReanalysisService
from qdash.api.services.seed_import_service import SeedImportService
from qdash.api.services.source_access_service import SourceAccessService
from qdash.api.services.task_file_service import TaskFileService
from qdash.api.services.task_result_service import TaskResultService
from qdash.api.services.task_service import TaskService
from qdash.api.services.user_avatar_service import UserAvatarService
from qdash.repository import (
    MongoActivityRepository,
    MongoBackendRepository,
    MongoCalibrationNoteRepository,
    MongoChipAdminRepository,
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
    MongoTaskResultRecordRepository,
    MongoUserAvatarRepository,
    MongoUserRepository,
)


@cached_dependency_provider
def get_agent_intervention_service() -> AgentInterventionService:
    """Get the agent intervention service instance."""
    return AgentInterventionService()


@cached_dependency_provider
def get_agent_intervention_forum_service() -> AgentInterventionForumService:
    """Get the service that opens the Forum thread of each agent intervention."""
    return AgentInterventionForumService()


@cached_dependency_provider
def get_agent_session_service() -> AgentSessionService:
    """Get the agent session service instance."""
    return AgentSessionService(intervention_service=get_agent_intervention_service())


@cached_dependency_provider
def get_agent_session_audit_service() -> AgentSessionAuditService:
    """Get the agent session audit service instance."""
    return AgentSessionAuditService()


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


def get_chip_config_setup() -> ChipConfigSetup:
    """Get the service that creates new chips' configuration directories.

    Not cached: the configuration tree is resolved per request, so a mount
    that appears after startup is picked up.
    """
    return ChipConfigSetup()


@cached_dependency_provider
def get_chip_service() -> ChipService:
    """Get the chip service instance.

    Returns
    -------
    ChipService
        The chip service

    """
    return ChipService(
        chip_repository=get_chip_repository(),
        execution_counter_repository=get_execution_counter_repository(),
        task_result_repository=get_task_result_repository(),
        chip_admin_repository=MongoChipAdminRepository(),
    )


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
def get_execution_group_service() -> ExecutionGroupService:
    """Get the service that groups executions by agent session."""
    return ExecutionGroupService(execution_history_repository=get_execution_history_repository())


@cached_dependency_provider
def get_execution_service() -> ExecutionService:
    """Get the execution service instance.

    Returns
    -------
    ExecutionService
        The execution service

    """
    return ExecutionService(
        execution_history_repository=get_execution_history_repository(),
        execution_lock_repository=get_execution_lock_repository(),
        task_result_history_repository=get_task_result_repository(),
    )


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
def get_calibration_service() -> CalibrationService:
    """Get the calibration service instance.

    Returns
    -------
    CalibrationService
        The calibration service

    """
    return CalibrationService(
        calibration_note_repository=get_calibration_note_repository(),
    )


@cached_dependency_provider
def get_device_topology_service() -> DeviceTopologyService:
    """Get the device topology service instance.

    Returns
    -------
    DeviceTopologyService
        The device topology service

    """
    return DeviceTopologyService(
        chip_repository=get_chip_repository(),
        calibration_note_repository=get_calibration_note_repository(),
        execution_repository=get_execution_history_repository(),
    )


@cached_dependency_provider
def get_metrics_service() -> MetricsService:
    """Get the metrics service instance.

    Returns
    -------
    MetricsService
        The metrics service

    """
    return MetricsService(
        task_result_repository=get_task_result_repository(),
        chip_repository=get_chip_repository(),
    )


@cached_dependency_provider
def get_task_result_service() -> TaskResultService:
    """Get the task result service instance.

    Returns
    -------
    TaskResultService
        The task result service

    """
    return TaskResultService(
        chip_repository=get_chip_repository(),
        task_result_repository=get_task_result_repository(),
        task_result_record_repository=MongoTaskResultRecordRepository(),
    )


@cached_dependency_provider
def get_evaluation_service() -> EvaluationService:
    """Get the calibration evaluation service instance.

    Cached so background runs stay referenced by one service for the
    lifetime of the worker.
    """
    return EvaluationService(
        chip_repository=get_chip_repository(),
        task_result_repository=get_task_result_repository(),
    )


def get_execution_triage_service() -> ExecutionTriageService:
    """Get the service of read-only Agent diagnoses of executions."""
    return ExecutionTriageService()


def get_run_triage_service() -> RunTriageService:
    """Get the service that claims, gates, and runs post-run triages."""
    return RunTriageService(agent_sessions=get_agent_session_service)


@cached_dependency_provider
def get_knowledge_draft_store() -> KnowledgeDraftStore:
    """Get the store of uploaded task-knowledge drafts."""
    return KnowledgeDraftStore()


@cached_dependency_provider
def get_tag_repository() -> MongoTagRepository:
    """Get the tag repository instance."""
    return MongoTagRepository()


@cached_dependency_provider
def get_backend_repository() -> MongoBackendRepository:
    """Get the backend repository instance."""
    return MongoBackendRepository()


@cached_dependency_provider
def get_backend_service() -> BackendService:
    """Get the backend listing service instance."""
    return BackendService(backend_repo=get_backend_repository())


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
def get_seed_import_service() -> SeedImportService:
    """Get the seed import service instance."""
    return SeedImportService(
        activity_repo=get_activity_repository(),
        param_version_repo=get_parameter_version_repository(),
        relation_repo=get_provenance_relation_repository(),
        user_repository=get_user_repository(),
        qubit_repo=get_qubit_calibration_repository(),
    )


@cached_dependency_provider
def get_manual_update_service() -> ManualUpdateService:
    """Get the manual parameter update service instance."""
    return ManualUpdateService(
        qubit_repo=get_qubit_calibration_repository(),
        coupling_repo=get_coupling_calibration_repository(),
        activity_repo=get_activity_repository(),
        param_version_repo=get_parameter_version_repository(),
        relation_repo=get_provenance_relation_repository(),
        task_result_repo=get_task_result_repository(),
        task_result_record_repo=MongoTaskResultRecordRepository(),
    )


@cached_dependency_provider
def get_provenance_service() -> ProvenanceService:
    """Get the provenance service instance."""
    return ProvenanceService(
        parameter_version_repo=get_parameter_version_repository(),
        provenance_relation_repo=get_provenance_relation_repository(),
        activity_repo=get_activity_repository(),
    )


@cached_dependency_provider
def get_forum_service() -> ForumService:
    """Get the forum service instance."""
    return ForumService(notification_service=get_notification_service())


@cached_dependency_provider
def get_agent_runtime() -> AgentRuntime:
    """Get the agent runtime instance."""
    return AgentRuntime()


@cached_dependency_provider
def get_source_access_service() -> SourceAccessService:
    """Get the read-only source access service for Agent investigations."""
    return SourceAccessService()


@cached_dependency_provider
def get_agent_investigation_service() -> AgentInvestigationService:
    """Get the service that opens a chat investigating a failed execution."""
    return AgentInvestigationService(
        execution_service=get_execution_service(),
        task_service=get_task_service(),
        source_service=get_source_access_service(),
    )


@cached_dependency_provider
def get_admin_service() -> AdminService:
    """Get the admin service instance."""
    return AdminService()


@cached_dependency_provider
def get_admin_execution_lock_service() -> AdminExecutionLockService:
    """Get the service that inspects and force-releases execution locks."""
    return AdminExecutionLockService(
        history_repo=get_execution_history_repository(),
        lock_repo=get_execution_lock_repository(),
    )


@cached_dependency_provider
def get_config_service() -> ConfigService:
    """Get the config service instance."""
    return ConfigService()


@cached_dependency_provider
def get_task_service() -> TaskService:
    """Get the task service instance."""
    return TaskService(
        task_definition_repository=get_task_definition_repository(),
        task_result_repository=get_task_result_repository(),
        task_result_record_repository=MongoTaskResultRecordRepository(),
        execution_history_repository=get_execution_history_repository(),
    )


@cached_dependency_provider
def get_note_service() -> NoteService:
    """Get the unified note service instance."""
    return NoteService(notification_service=get_notification_service())


@cached_dependency_provider
def get_notification_service() -> NotificationService:
    """Get the notification service instance."""
    return NotificationService()


@cached_dependency_provider
def get_agent_chat_session_service() -> AgentChatSessionService:
    """Get the agent chat session service instance."""
    return AgentChatSessionService()


@cached_dependency_provider
def get_agent_chat_share_service() -> AgentChatShareService:
    """Get the service for chat snapshots shared with a project."""
    return AgentChatShareService()


@cached_dependency_provider
def get_cryostat_repository() -> MongoCryostatRepository:
    """Get the cryostat repository instance."""
    return MongoCryostatRepository()


@cached_dependency_provider
def get_cryostat_service() -> CryostatService:
    """Get the cryostat service instance."""
    return CryostatService(cryostat_repository=get_cryostat_repository())


@cached_dependency_provider
def get_dashboard_repository() -> MongoDashboardRepository:
    """Get the dashboard repository instance."""
    return MongoDashboardRepository()


@cached_dependency_provider
def get_dashboard_service() -> DashboardService:
    """Get the dashboard service instance."""
    return DashboardService(
        dashboard_repository=get_dashboard_repository(),
        metric_script_repository=get_metric_script_repository(),
        metric_script_service=get_metric_script_service(),
    )


@cached_dependency_provider
def get_dashboard_bundle_service() -> DashboardBundleService:
    """Get the dashboard bundle service instance."""
    return DashboardBundleService(
        dashboard_service=get_dashboard_service(),
        metric_script_service=get_metric_script_service(),
        metric_script_repository=get_metric_script_repository(),
    )


@cached_dependency_provider
def get_metric_script_repository() -> MongoMetricScriptRepository:
    """Get the metric script repository instance."""
    return MongoMetricScriptRepository()


@cached_dependency_provider
def get_metric_script_service() -> MetricScriptService:
    """Get the metric script service instance."""
    return MetricScriptService(
        metric_script_repository=get_metric_script_repository(),
        dashboard_repository=get_dashboard_repository(),
        chip_repository=get_chip_repository(),
        metrics_service=get_metrics_service(),
        task_result_repository=get_task_result_repository(),
    )


@cached_dependency_provider
def get_cooldown_repository() -> MongoCooldownRepository:
    """Get the cool-down repository instance."""
    return MongoCooldownRepository()


@cached_dependency_provider
def get_cooldown_wiring_event_repository() -> MongoCooldownWiringEventRepository:
    """Get the cool-down wiring event repository instance."""
    return MongoCooldownWiringEventRepository()


@cached_dependency_provider
def get_cooldown_service() -> CooldownService:
    """Get the cool-down service instance."""
    return CooldownService(
        cooldown_repository=get_cooldown_repository(),
        cryostat_repository=get_cryostat_repository(),
    )


@cached_dependency_provider
def get_cooldown_wiring_event_service() -> CooldownWiringEventService:
    """Get the cool-down wiring event service instance."""
    return CooldownWiringEventService(
        cooldown_repository=get_cooldown_repository(),
        wiring_event_repository=get_cooldown_wiring_event_repository(),
    )


@cached_dependency_provider
def get_user_repository() -> MongoUserRepository:
    """Get the user repository instance."""
    return MongoUserRepository()


@cached_dependency_provider
def get_user_avatar_service() -> UserAvatarService:
    """Get the user avatar settings service instance."""
    return UserAvatarService(store=MongoUserAvatarRepository())


@cached_dependency_provider
def get_auth_service() -> AuthService:
    """Get the auth service instance."""
    return AuthService(
        user_repository=get_user_repository(),
        project_service=get_project_service(),
    )


@cached_dependency_provider
def get_project_repository() -> MongoProjectRepository:
    """Get the project repository instance."""
    return MongoProjectRepository()


@cached_dependency_provider
def get_membership_repository() -> MongoProjectMembershipRepository:
    """Get the project membership repository instance."""
    return MongoProjectMembershipRepository()


@cached_dependency_provider
def get_project_service() -> ProjectService:
    """Get the project service instance."""
    return ProjectService(
        project_repo=get_project_repository(),
        membership_repo=get_membership_repository(),
        user_repo=get_user_repository(),
    )


@cached_dependency_provider
def get_project_import_service() -> ProjectImportService:
    """Get the cross-project import service instance."""
    return ProjectImportService()


@cached_dependency_provider
def get_task_file_service() -> TaskFileService:
    """Get the task file service instance."""
    return TaskFileService()


@cached_dependency_provider
def get_file_service() -> FileService:
    """Get the file service instance."""
    return FileService()


def get_config_file_service(
    default_service: Annotated[FileService, Depends(get_file_service)],
    backend: Annotated[
        str | None,
        Query(
            description=(
                "Backend whose configuration tree to access; defaults to the configured "
                "default backend"
            )
        ),
    ] = None,
) -> FileService:
    """Get the config workspace service of ``backend``, or the default workspace's."""
    if backend is None or backend.strip() == "":
        return default_service
    return FileService(backend=backend)


@cached_dependency_provider
def get_reanalysis_service() -> ReanalysisService:
    """Get the spectroscopy-reanalysis service instance."""
    return ReanalysisService()


@cached_dependency_provider
def get_flow_repository() -> MongoFlowRepository:
    """Get the flow repository instance."""
    return MongoFlowRepository()


@cached_dependency_provider
def get_calibration_pipeline_service() -> "CalibrationPipelineService":
    """Get the calibration pipeline service instance."""
    from fastapi import HTTPException

    from qdash.api.services.calibration_pipeline_service import CalibrationPipelineService

    def task_catalog(backend: str) -> "dict[str, TaskInfo]":
        try:
            tasks = get_task_file_service().list_task_info(backend).tasks
        except HTTPException as exc:
            # The preflight must not pass a spec it could not check.
            raise LookupError(str(exc.detail)) from exc
        return {task.name: task for task in tasks}

    def qubit_data(project_id: str, chip_id: str, qid: str) -> dict[str, Any]:
        return get_qubit_calibration_repository().get_calibration_data(
            project_id=project_id, chip_id=chip_id, qid=qid
        )

    def source_run_parameters(project_id: str, task_id: str) -> dict[str, Any] | None:
        results = get_task_result_repository().find(
            {"project_id": project_id, "task_id": task_id}, limit=1
        )
        return dict(results[0].run_parameters) if results else None

    def backend_tasks(backend: str) -> list[str]:
        return get_task_file_service().enabled_task_names(backend)

    return CalibrationPipelineService(
        task_definition_repository=get_task_definition_repository(),
        backend_tasks=backend_tasks,
        task_catalog=task_catalog,
        qubit_data=qubit_data,
        source_run_parameters=source_run_parameters,
    )


def get_pipeline_plan_service() -> "PipelinePlanService":
    """Get the stored calibration pipeline plan service instance."""
    from qdash.api.services.calibration_pipeline_plan_service import PipelinePlanService

    return PipelinePlanService(get_calibration_pipeline_service())


@cached_dependency_provider
def get_calibration_session_service() -> "CalibrationSessionService":
    """Get the calibration session service instance."""
    from qdash.api.services.calibration_session.service import CalibrationSessionService

    return CalibrationSessionService(execution_service=get_execution_service())


@cached_dependency_provider
def get_calibration_session_audit_service() -> "CalibrationSessionAuditService":
    """Get the calibration session audit service, with the agent session audit's timeline."""
    from qdash.api.services.calibration_session.audit import CalibrationSessionAuditService

    return CalibrationSessionAuditService(agent_timeline=get_agent_session_audit_service().timeline)


@cached_dependency_provider
def get_flow_service() -> "FlowService":
    """Get the flow service instance."""
    from qdash.api.services.flow import FlowService

    return FlowService(
        flow_repository=get_flow_repository(),
        execution_lock_repository=get_execution_lock_repository(),
        chip_repository=get_chip_repository(),
        reconcile_locks=get_execution_service().reconcile_project_locks,
        project_repository=get_project_repository(),
    )


@cached_dependency_provider
def get_flow_schedule_service() -> "FlowScheduleService":
    """Get the flow schedule service instance."""
    from qdash.api.services.flow_schedule_service import FlowScheduleService

    return FlowScheduleService(
        flow_repository=get_flow_repository(),
    )


def clear_dependency_caches() -> None:
    """Clear cached dependency providers."""
    _clear_dependency_caches()
