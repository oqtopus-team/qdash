"""Plugins router for QDash API."""

from fastapi import APIRouter

from qdash.api.lib.auth import CurrentUserDep
from qdash.api.schemas.plugins import ListPluginsResponse
from qdash.api.services.plugin_service import list_plugins as list_installed_plugins

router = APIRouter()


@router.get(
    "/plugins",
    summary="List installed plugins",
    description=(
        "Return the plugin SDK contract version, every installed qdash.plugins plugin with "
        "what it contributes and whether config/app/plugins.yaml enables it, and the problems "
        "QDash would hit loading them."
    ),
    operation_id="listPlugins",
)
def list_plugins(user: CurrentUserDep) -> ListPluginsResponse:
    """List the installed plugins and their diagnostics."""
    return list_installed_plugins()
