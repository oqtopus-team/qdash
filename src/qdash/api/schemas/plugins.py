"""Schema definitions for the plugins router."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class PluginIssue(BaseModel):
    """One problem the plugin diagnostics found; an ``error`` makes the setup unhealthy."""

    severity: Literal["error", "warning"]
    code: str = Field(description="Stable identifier of the kind of problem")
    message: str
    source: str = Field(default="", description="Where the problem comes from")


class PluginInfo(BaseModel):
    """An installed ``qdash.plugins`` plugin and the names of what it contributes.

    ``status`` is its single state. A plugin whose spec did not load has only its ID, origin,
    status, and distribution metadata, and empty contribution lists.
    """

    id: str
    name: str
    version: str | None = Field(
        default=None, description="Version its PluginSpec declares; null when it did not load"
    )
    required_sdk_api_version: str | None = Field(
        default=None,
        description=(
            "Plugin SDK contract version it declares, as MAJOR.MINOR.PATCH; null when its "
            "spec did not load or the version is malformed"
        ),
    )
    distribution_version: str | None = Field(
        default=None, description="Version of the installed package that provides it, if known"
    )
    origin: str = Field(description="The entry point or registration that provides it")
    status: Literal["enabled", "disabled", "incompatible", "unavailable", "failed"] = Field(
        description=(
            "enabled; disabled in config/app/plugins.yaml; built for an SDK contract this "
            "QDash cannot honor; missing a module it needs; or failing to load otherwise"
        ),
    )
    compatibility_status: Literal["compatible", "incompatible", "unknown"] = Field(
        description="Whether QDash honors its SDK contract; unknown when its spec did not load",
    )
    backends: list[str]
    tasks: list[str] = Field(description="Backends it adds calibration tasks to")
    target_planners: list[str] = Field(description="Target planners, which choose a step's targets")
    scheduling_policies: list[str] = Field(
        description="Policies that order a step's ready work on the scheduler"
    )
    hooks: list[str]
    before_hooks: list[str]
    routes: list[str]
    agent_tools: list[str]
    exporters: list[str]
    knowledge: list[str] = Field(description="Task-knowledge sources it contributes")
    topologies: list[str] = Field(
        description="Chip topology IDs its backend manifests ship; empty when disabled",
    )
    capabilities: dict[str, list[str]] = Field(
        description="Capability names each backend manifest of a loaded plugin declares",
    )
    missing_dependencies: list[str] = Field(description="Modules it needs that cannot be found")
    warnings: list[str] = Field(
        description="Warnings about it that do not stop QDash from using it"
    )


class PluginsConfigInfo(BaseModel):
    """What config/app/plugins.yaml configures, or why it could not be read."""

    default_backend: str = Field(description="Backend used when a request names none")
    configured_backends: list[str] = Field(description="Backends configured under backends")
    backend_work_pools: dict[str, str] = Field(
        description="Prefect work pool that runs each configured backend"
    )
    default_work_pool: str = Field(
        description="Work pool of every backend that does not set work_pool"
    )
    load_error: str | None = Field(
        default=None, description="Why plugins.yaml could not be loaded; null when it loaded"
    )


class ListPluginsResponse(BaseModel):
    """The installed plugins and the problems QDash would hit loading them."""

    installed_sdk_api_version: str = Field(
        description="Plugin SDK contract version this QDash provides"
    )
    ok: bool = Field(description="Whether no issue is an error")
    config: PluginsConfigInfo
    plugins: list[PluginInfo]
    issues: list[PluginIssue]


class PluginAgentToolInfo(BaseModel):
    """An agent tool an enabled plugin contributes."""

    plugin_id: str = Field(description="ID of the plugin that contributes the tool")
    name: str = Field(description="Tool name, unique within the plugin")
    description: str = Field(description="What the tool does, for the agent")
    input_schema: dict[str, Any] = Field(
        description="JSON Schema object describing the tool's arguments"
    )
    read_only: bool = Field(description="False when the tool changes state")


class ListPluginAgentToolsResponse(BaseModel):
    """The agent tools of the enabled plugins, in plugin ID order."""

    tools: list[PluginAgentToolInfo]


class InvokePluginAgentToolRequest(BaseModel):
    """The arguments to run a plugin agent tool with."""

    arguments: dict[str, Any] = Field(
        default_factory=dict, description="JSON object checked against the tool's input_schema"
    )
    require_read_only: bool = Field(
        default=False,
        description=(
            "Run the tool only if the instance built for this request is read-only; otherwise "
            "reject with 409. A client that skipped its write approval because the listing "
            "showed the tool as read-only sets this."
        ),
    )


class InvokePluginAgentToolResponse(BaseModel):
    """The JSON result of a plugin agent tool."""

    plugin_id: str
    tool_name: str
    result: Any = Field(description="The tool's JSON-serializable result")
