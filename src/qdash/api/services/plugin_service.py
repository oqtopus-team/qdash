"""Report the installed plugins and run their agent tools through the API."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from qdash.api.lib.errors import (
    ConflictError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.schemas.plugins import (
    InvokePluginAgentToolResponse,
    ListPluginAgentToolsResponse,
    ListPluginsResponse,
    PluginAgentToolInfo,
    PluginInfo,
    PluginIssue,
    PluginsConfigInfo,
)
from qdash.common.plugins import (
    AgentToolArgumentsError,
    AgentToolExecutionError,
    AgentToolNotFoundError,
    LoadedPluginAgentTool,
    PluginAgentTool,
    collect_plugin_diagnostics,
    list_plugin_agent_tools,
    load_plugin_agent_tool,
)
from qdash.plugin_sdk import AgentToolContext

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)


def list_plugins() -> ListPluginsResponse:
    """Return every installed plugin, disabled ones included, and the problems found.

    Module paths are not checked, so no plugin module is searched or imported here.
    """
    report = collect_plugin_diagnostics()
    return ListPluginsResponse(
        installed_sdk_api_version=report.installed_sdk_api_version,
        ok=report.ok,
        config=PluginsConfigInfo.model_validate(report.config.to_dict()),
        plugins=[PluginInfo.model_validate(plugin.to_dict()) for plugin in report.plugins],
        issues=[PluginIssue.model_validate(issue.to_dict()) for issue in report.issues],
    )


def _tool_info(tool: PluginAgentTool) -> PluginAgentToolInfo:
    return PluginAgentToolInfo(
        plugin_id=tool.plugin_id,
        name=tool.name,
        description=tool.description,
        input_schema=dict(tool.input_schema),
        read_only=tool.read_only,
    )


def _execution_failed(plugin_id: str, tool_name: str, error: Exception) -> OperationFailedError:
    # The message names the plugin and tool only; it is logged, not returned.
    logger.warning("%s", error)
    return OperationFailedError(
        code="plugin_agent_tool_failed",
        message=f"Plugin agent tool {plugin_id}/{tool_name} failed",
    )


def list_agent_tools() -> ListPluginAgentToolsResponse:
    """Return the agent tools of the enabled plugins; a tool that cannot load is left out."""
    return ListPluginAgentToolsResponse(tools=[_tool_info(t) for t in list_plugin_agent_tools()])


def load_agent_tool(plugin_id: str, tool_name: str) -> LoadedPluginAgentTool:
    """Build one plugin agent tool, once, for a caller to authorize and then invoke.

    Its ``info`` holds the metadata, such as ``read_only``, read from the same instance that
    :func:`invoke_agent_tool` later runs.

    Raises:
        NotFoundError: No enabled plugin contributes the tool.
        OperationFailedError: The tool cannot be loaded.
    """
    try:
        return load_plugin_agent_tool(plugin_id, tool_name)
    except AgentToolNotFoundError as error:
        raise NotFoundError(str(error)) from None
    except AgentToolExecutionError as error:
        raise _execution_failed(plugin_id, tool_name, error) from None


def require_read_only_tool(tool: LoadedPluginAgentTool) -> None:
    """Refuse a loaded tool that changes state when the caller asked only for a read-only one.

    A client that skipped its own write approval because the listing showed the tool as
    read-only sends ``require_read_only``; the instance that would run decides.

    Raises:
        ConflictError: The loaded instance reports that it changes state.
    """
    if not tool.info.read_only:
        msg = (
            f"Plugin agent tool {tool.info.plugin_id}/{tool.info.name} changes state "
            "(read_only false) and needs explicit approval; it was not run"
        )
        raise ConflictError(msg)


def invoke_agent_tool(
    tool: LoadedPluginAgentTool,
    arguments: Mapping[str, Any],
    *,
    project_id: str | None,
    username: str,
) -> InvokePluginAgentToolResponse:
    """Run the loaded plugin agent tool for ``username`` and return its result.

    Raises:
        ValidationError: The arguments do not satisfy the tool's input schema.
        OperationFailedError: The tool failed or returned no strict JSON.
    """
    plugin_id, tool_name = tool.info.plugin_id, tool.info.name
    context = AgentToolContext(project_id=project_id, username=username)
    try:
        result = tool.invoke(arguments, context)
    except AgentToolArgumentsError as error:
        raise ValidationError(str(error)) from None
    except AgentToolExecutionError as error:
        raise _execution_failed(plugin_id, tool_name, error) from None
    return InvokePluginAgentToolResponse(plugin_id=plugin_id, tool_name=tool_name, result=result)
