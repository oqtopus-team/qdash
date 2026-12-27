"""Providers of the administration services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_execution_history_repository,
    get_execution_lock_repository,
)
from qdash.api.services.admin_execution_lock_service import AdminExecutionLockService
from qdash.api.services.admin_service import AdminService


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
