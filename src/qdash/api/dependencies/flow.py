"""Providers of the flow services."""

from typing import TYPE_CHECKING

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.execution import get_execution_service
from qdash.api.dependencies.repositories import (
    get_chip_repository,
    get_execution_lock_repository,
    get_flow_repository,
    get_project_repository,
)

if TYPE_CHECKING:
    from qdash.api.services.flow import FlowService
    from qdash.api.services.flow_schedule_service import FlowScheduleService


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
