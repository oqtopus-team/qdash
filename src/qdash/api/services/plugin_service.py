"""Report the installed plugins through the API."""

from __future__ import annotations

from qdash.api.schemas.plugins import ListPluginsResponse, PluginInfo, PluginIssue
from qdash.common.plugins import collect_plugin_diagnostics


def list_plugins() -> ListPluginsResponse:
    """Return every installed plugin, disabled ones included, and the problems found.

    Module paths are not checked, so no plugin module is searched or imported here.
    """
    report = collect_plugin_diagnostics()
    return ListPluginsResponse(
        sdk_api_version=report.sdk_api_version,
        ok=report.ok,
        plugins=[PluginInfo.model_validate(plugin.to_dict()) for plugin in report.plugins],
        issues=[PluginIssue.model_validate(issue.to_dict()) for issue in report.issues],
    )
