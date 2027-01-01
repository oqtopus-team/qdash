"""Provider of the plugin hook settings service."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.services.plugin_hook_service import PluginHookService
from qdash.repository.plugin_hook_setting import MongoPluginHookSettingRepository


@cached_dependency_provider
def get_plugin_hook_service() -> PluginHookService:
    """Get the plugin hook settings service instance."""
    return PluginHookService(MongoPluginHookSettingRepository())
