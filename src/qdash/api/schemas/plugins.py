"""Schema definitions for the plugins router."""

from typing import Literal

from pydantic import BaseModel, Field


class PluginIssue(BaseModel):
    """One problem the plugin diagnostics found; an ``error`` makes the setup unhealthy."""

    severity: Literal["error", "warning"]
    code: str = Field(description="Stable identifier of the kind of problem")
    message: str
    source: str = Field(default="", description="Where the problem comes from")


class PluginInfo(BaseModel):
    """An installed ``qdash.plugins`` plugin and the names of what it contributes."""

    id: str
    name: str
    version: str
    sdk_api_version: str = Field(description="Plugin SDK contract version it was built against")
    origin: str = Field(description="The entry point or registration that provides it")
    enabled: bool = Field(description="False when config/app/plugins.yaml disables it")
    backends: list[str]
    tasks: list[str] = Field(description="Backends it adds calibration tasks to")
    schedulers: list[str]
    hooks: list[str]
    before_hooks: list[str]
    routes: list[str]
    agent_tools: list[str]
    exporters: list[str]


class ListPluginsResponse(BaseModel):
    """The installed plugins and the problems QDash would hit loading them."""

    sdk_api_version: str = Field(description="Plugin SDK contract version this QDash provides")
    ok: bool = Field(description="Whether no issue is an error")
    plugins: list[PluginInfo]
    issues: list[PluginIssue]
