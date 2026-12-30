"""``Annotated`` dependency aliases for the services that many routes inject.

Each alias wraps the provider from :mod:`qdash.api.dependencies`, so
``app.dependency_overrides[get_..._service]`` replaces it exactly as before. Services injected by
only a few routes keep the spelled-out ``Annotated[..., Depends(...)]`` form.
"""

from typing import Annotated

from fastapi import Depends

from qdash.api.dependencies import (
    get_admin_service,
    get_agent_chat_session_service,
    get_agent_feedback_forum_service,
    get_agent_session_service,
    get_calibration_session_audit_service,
    get_calibration_session_service,
    get_chip_service,
    get_cooldown_service,
    get_cryostat_service,
    get_evaluation_service,
    get_execution_service,
    get_execution_triage_service,
    get_flow_schedule_service,
    get_flow_service,
    get_forum_service,
    get_knowledge_draft_store,
    get_mcp_usage_service,
    get_plugin_hook_service,
    get_project_import_service,
    get_project_service,
    get_provenance_service,
    get_run_triage_service,
    get_task_file_service,
    get_task_result_service,
    get_task_service,
)
from qdash.api.services.admin_service import AdminService
from qdash.api.services.agent.chat.service import AgentChatSessionService
from qdash.api.services.agent.evaluation import EvaluationService
from qdash.api.services.agent.session.service import AgentSessionService
from qdash.api.services.agent.triage.execution_service import ExecutionTriageService
from qdash.api.services.agent.triage.run_service import RunTriageService
from qdash.api.services.calibration_session.audit import CalibrationSessionAuditService
from qdash.api.services.calibration_session.service import CalibrationSessionService
from qdash.api.services.chip import ChipService
from qdash.api.services.cooldown_service import CooldownService
from qdash.api.services.cryostat_service import CryostatService
from qdash.api.services.execution import ExecutionService
from qdash.api.services.flow import FlowService
from qdash.api.services.flow_schedule_service import FlowScheduleService
from qdash.api.services.forum import ForumService
from qdash.api.services.forum.agent_feedback import AgentFeedbackForumService
from qdash.api.services.knowledge_draft_service import KnowledgeDraftStore
from qdash.api.services.mcp_usage import McpUsageService
from qdash.api.services.plugin_hook_service import PluginHookService
from qdash.api.services.project_import import ProjectImportService
from qdash.api.services.project_service import ProjectService
from qdash.api.services.provenance import ProvenanceService
from qdash.api.services.task_file_service import TaskFileService
from qdash.api.services.task_result_service import TaskResultService
from qdash.api.services.task_service import TaskService

AdminServiceDep = Annotated[AdminService, Depends(get_admin_service)]
AgentChatSessionServiceDep = Annotated[
    AgentChatSessionService, Depends(get_agent_chat_session_service)
]
AgentFeedbackForumServiceDep = Annotated[
    AgentFeedbackForumService, Depends(get_agent_feedback_forum_service)
]
AgentSessionServiceDep = Annotated[AgentSessionService, Depends(get_agent_session_service)]
CalibrationSessionAuditServiceDep = Annotated[
    CalibrationSessionAuditService, Depends(get_calibration_session_audit_service)
]
CalibrationSessionServiceDep = Annotated[
    CalibrationSessionService, Depends(get_calibration_session_service)
]
ChipServiceDep = Annotated[ChipService, Depends(get_chip_service)]
CooldownServiceDep = Annotated[CooldownService, Depends(get_cooldown_service)]
CryostatServiceDep = Annotated[CryostatService, Depends(get_cryostat_service)]
EvaluationServiceDep = Annotated[EvaluationService, Depends(get_evaluation_service)]
ExecutionServiceDep = Annotated[ExecutionService, Depends(get_execution_service)]
ExecutionTriageServiceDep = Annotated[ExecutionTriageService, Depends(get_execution_triage_service)]
FlowScheduleServiceDep = Annotated[FlowScheduleService, Depends(get_flow_schedule_service)]
FlowServiceDep = Annotated[FlowService, Depends(get_flow_service)]
ForumServiceDep = Annotated[ForumService, Depends(get_forum_service)]
KnowledgeDraftStoreDep = Annotated[KnowledgeDraftStore, Depends(get_knowledge_draft_store)]
McpUsageServiceDep = Annotated[McpUsageService, Depends(get_mcp_usage_service)]
PluginHookServiceDep = Annotated[PluginHookService, Depends(get_plugin_hook_service)]
ProjectImportServiceDep = Annotated[ProjectImportService, Depends(get_project_import_service)]
ProjectServiceDep = Annotated[ProjectService, Depends(get_project_service)]
ProvenanceServiceDep = Annotated[ProvenanceService, Depends(get_provenance_service)]
RunTriageServiceDep = Annotated[RunTriageService, Depends(get_run_triage_service)]
TaskFileServiceDep = Annotated[TaskFileService, Depends(get_task_file_service)]
TaskResultServiceDep = Annotated[TaskResultService, Depends(get_task_result_service)]
TaskServiceDep = Annotated[TaskService, Depends(get_task_service)]
