"""Plugins router for QDash API."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from qdash.api.lib.auth import CurrentUserDep
from qdash.api.lib.project import authorize_plugin_agent_tool, get_project_id_from_header
from qdash.api.schemas.plugins import (
    InvokePluginAgentToolRequest,
    InvokePluginAgentToolResponse,
    ListPluginAgentToolsResponse,
    ListPluginsResponse,
)
from qdash.api.services.plugin_service import (
    invoke_agent_tool,
    list_agent_tools,
    load_agent_tool,
    require_read_only_tool,
)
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


@router.get(
    "/plugins/agent-tools",
    summary="List plugin agent tools",
    description=(
        "Return the agent tools that enabled qdash.plugins plugins contribute, with their "
        "input schema and whether they only read. A tool whose target cannot load is left out."
    ),
    operation_id="listPluginAgentTools",
)
def list_plugin_agent_tools(user: CurrentUserDep) -> ListPluginAgentToolsResponse:
    """List the agent tools of the enabled plugins."""
    return list_agent_tools()


@router.post(
    "/plugins/agent-tools/{plugin_id}/{tool_name}/invoke",
    summary="Invoke a plugin agent tool",
    description=(
        "Run one plugin agent tool with a JSON object of arguments, checked against its input "
        "schema. The optional X-Project-Id header names the project the tool runs in. A "
        "read-only tool needs viewer access to that project, or no project. A tool that changes "
        "state (read_only false) needs editor access to the project, or, without the header, "
        "system admin privileges; otherwise the request is rejected with 403. With "
        "require_read_only true, a tool that changes state is rejected with 409 and never runs, "
        "whatever the caller's privileges."
    ),
    operation_id="invokePluginAgentTool",
)
def invoke_plugin_agent_tool(
    plugin_id: Annotated[str, Path(description="ID of the plugin that contributes the tool")],
    tool_name: Annotated[str, Path(description="Name of the tool within the plugin")],
    request: InvokePluginAgentToolRequest,
    user: CurrentUserDep,
    project_id_header: Annotated[str | None, Depends(get_project_id_from_header)] = None,
) -> InvokePluginAgentToolResponse:
    """Check the caller may run the plugin agent tool, then run it and return its result.

    The tool is built once: the ``require_read_only`` and permission checks read
    ``read_only`` from the same instance that then runs.
    """
    tool = load_agent_tool(plugin_id, tool_name)
    if request.require_read_only:
        require_read_only_tool(tool)
    project = authorize_plugin_agent_tool(user, project_id_header, read_only=tool.info.read_only)
    return invoke_agent_tool(
        tool,
        request.arguments,
        project_id=project.project_id if project is not None else None,
        username=user.username,
    )
