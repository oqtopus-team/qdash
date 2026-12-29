"""Providers of the configuration, backend, and file services."""

from typing import Annotated

from fastapi import Depends, Query

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.repositories import get_backend_repository
from qdash.api.services.backend_service import BackendService
from qdash.api.services.config_service import ConfigService
from qdash.api.services.file_service import FileService


@cached_dependency_provider
def get_backend_service() -> BackendService:
    """Get the backend listing service instance."""
    return BackendService(backend_repo=get_backend_repository())


@cached_dependency_provider
def get_config_service() -> ConfigService:
    """Get the config service instance."""
    return ConfigService()


@cached_dependency_provider
def get_file_service() -> FileService:
    """Get the file service instance."""
    return FileService(lease_checkout=True)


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
    return FileService(backend=backend, lease_checkout=True)
