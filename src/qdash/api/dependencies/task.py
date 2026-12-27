"""Providers of the task, task result, and task file services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_chip_repository,
    get_execution_history_repository,
    get_task_definition_repository,
    get_task_result_repository,
)
from qdash.api.services.knowledge_draft_service import KnowledgeDraftStore
from qdash.api.services.reanalysis import ReanalysisService
from qdash.api.services.task_file_service import TaskFileService
from qdash.api.services.task_result_service import TaskResultService
from qdash.api.services.task_service import TaskService
from qdash.repository import MongoTaskResultRecordRepository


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
def get_knowledge_draft_store() -> KnowledgeDraftStore:
    """Get the store of uploaded task-knowledge drafts."""
    return KnowledgeDraftStore()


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
def get_task_file_service() -> TaskFileService:
    """Get the task file service instance."""
    return TaskFileService()


@cached_dependency_provider
def get_reanalysis_service() -> ReanalysisService:
    """Get the spectroscopy-reanalysis service instance."""
    return ReanalysisService()
