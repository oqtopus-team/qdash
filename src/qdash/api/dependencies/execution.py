"""Providers of the execution services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_execution_history_repository,
    get_execution_lock_repository,
    get_task_result_repository,
)
from qdash.api.services.execution import ExecutionService
from qdash.api.services.execution_group_service import ExecutionGroupService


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
