"""Providers of the project services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import (
    get_membership_repository,
    get_project_repository,
    get_user_repository,
)
from qdash.api.services.project_import import ProjectImportService
from qdash.api.services.project_service import ProjectService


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
