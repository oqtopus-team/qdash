"""Provider of the MCP usage service."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.services.mcp_usage import McpUsageService


@cached_dependency_provider
def get_mcp_usage_service() -> McpUsageService:
    """Get the MCP usage service instance."""
    return McpUsageService()
