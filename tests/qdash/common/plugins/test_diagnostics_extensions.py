"""Diagnostics report disabled plugins, the new extension points, and their references."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.plugins import collect_plugin_diagnostics, format_plugin_list, register_plugin
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolSpec,
    ApiRouteSpec,
    BackendSpec,
    BeforeHookSpec,
    ExporterSpec,
    PluginSpec,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv


def _plugin(plugin_id: str, package: str, *, backend: str = "") -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        backends=(BackendSpec(name=backend, adapter=f"{package}.ext:Backend"),) if backend else (),
        before_hooks=(BeforeHookSpec(name="gate", target=f"{package}.ext:gate"),),
        routes=(ApiRouteSpec(name="api", target=f"{package}.ext:router"),),
        agent_tools=(AgentToolSpec(name="tool", target=f"{package}.missing_tools:tool"),),
        exporters=(ExporterSpec(name="export", target=f"{package}.ext:export"),),
        config_schema=f"{package}.missing_config:Config",
    )


def test_a_report_lists_disabled_plugins_and_every_extension_point(
    plugin_env: PluginEnv,
) -> None:
    package = plugin_env.package_dir.name
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_plugin("on-lab", package))
    register_plugin(_plugin("off-lab", package))

    report = collect_plugin_diagnostics()

    summaries = {plugin.id: plugin for plugin in report.plugins}
    assert summaries["on-lab"].enabled
    assert not summaries["off-lab"].enabled
    assert summaries["on-lab"].to_dict() | {"origin": ""} == {
        "id": "on-lab",
        "name": "on-lab",
        "origin": "",
        "version": "1.0.0",
        "required_sdk_api_version": PLUGIN_SDK_API_VERSION,
        "distribution_version": None,
        "status": "enabled",
        "compatibility_status": "compatible",
        "backends": (),
        "tasks": (),
        "target_planners": (),
        "scheduling_policies": (),
        "hooks": (),
        "before_hooks": ("gate",),
        "routes": ("api",),
        "agent_tools": ("tool",),
        "exporters": ("export",),
        "knowledge": (),
        "topologies": (),
        "capabilities": {},
        "missing_dependencies": (),
        "warnings": (),
    }
    off = summaries["off-lab"]
    assert (off.status, off.compatibility_status) == ("disabled", "compatible")
    listing = format_plugin_list(report)
    assert "off-lab 1.0.0 (off-lab), SDK API" in listing
    assert "[disabled]" in listing
    assert "before-hooks: gate" in listing


def test_a_disabled_plugin_does_not_conflict_with_an_enabled_one(plugin_env: PluginEnv) -> None:
    package = plugin_env.package_dir.name
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_plugin("on-lab", package, backend="lab"))
    register_plugin(_plugin("off-lab", package, backend="lab"))

    report = collect_plugin_diagnostics()

    assert "duplicate_backend" not in {issue.code for issue in report.issues}


def test_a_config_entry_for_an_unknown_plugin_is_a_warning(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml("plugins: {ghost: {enabled: true}}\n")

    report = collect_plugin_diagnostics()

    [issue] = [issue for issue in report.issues if issue.code == "plugin_config_unknown"]
    assert issue.severity == "warning"
    assert "'ghost'" in issue.message
    assert report.ok


def test_check_modules_covers_the_new_references_of_enabled_plugins(
    plugin_env: PluginEnv,
) -> None:
    package = plugin_env.package_dir.name
    plugin_env.module("ext", "")
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_plugin("on-lab", package))
    register_plugin(_plugin("off-lab", package))

    report = collect_plugin_diagnostics(check_modules=True)

    missing = sorted(issue.source for issue in report.issues if issue.code == "module_not_found")
    assert missing == [
        "qdash.plugins plugin 'on-lab' agent tool 'tool'",
        "qdash.plugins plugin 'on-lab' config schema",
    ]
    assert not report.ok
