"""Providers of the authentication and user services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.dependencies.project import get_project_service
from qdash.api.dependencies.repositories import get_user_repository
from qdash.api.services.auth_service import AuthService
from qdash.api.services.mcp_access import McpAccessService
from qdash.api.services.user_avatar_service import UserAvatarService
from qdash.repository import MongoUserAvatarRepository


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
def get_mcp_access_service() -> McpAccessService:
    return McpAccessService(get_user_repository())
