"""Providers of the agent runtime and the agent, chat, triage, and evaluation services."""

from qdash.agent.runtime import AgentRuntime
from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.execution import get_execution_service
from qdash.api.dependencies.repositories import get_chip_repository, get_task_result_repository
from qdash.api.dependencies.task import get_task_service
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
from qdash.api.services.source_access_service import SourceAccessService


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
def get_agent_chat_session_service() -> AgentChatSessionService:
    """Get the agent chat session service instance."""
    return AgentChatSessionService()


@cached_dependency_provider
def get_agent_chat_share_service() -> AgentChatShareService:
    """Get the service for chat snapshots shared with a project."""
    return AgentChatShareService()
