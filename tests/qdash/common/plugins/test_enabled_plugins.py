"""``plugins.yaml`` enables, disables, and configures each plugin by id."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

from qdash.common.config.plugins import (
    PluginsConfig,
    get_plugin_config,
    is_plugin_enabled,
    load_plugins_config,
)
from qdash.common.plugins import (
    collect_plugin_diagnostics,
    discover_plugins,
    discover_plugins_with_errors,
    get_plugin,
    iter_agent_tool_specs,
    iter_before_hook_specs,
    iter_exporter_specs,
    iter_hook_specs,
    iter_route_specs,
    register_plugin,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolSpec,
    ApiRouteSpec,
    BeforeHookSpec,
    ExporterSpec,
    HookSpec,
    PluginSpec,
)
from tests.qdash.common.plugins.conftest import PACKAGE

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv


def _spec(plugin_id: str) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        hooks=(HookSpec(name="hook", target="lab.hooks:hook"),),
        before_hooks=(BeforeHookSpec(name="gate", target="lab.hooks:gate"),),
        routes=(ApiRouteSpec(name="api", target="lab.api:router"),),
        agent_tools=(AgentToolSpec(name="tool", target="lab.tools:tool"),),
        exporters=(ExporterSpec(name="export", target="lab.export:Exporter"),),
    )


def test_plugins_default_to_enabled_with_no_config() -> None:
    config = PluginsConfig()

    assert config.plugins == {}


def test_plugin_entries_are_parsed(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml(
        """
        plugins:
          slack:
            config:
              channel_id: C42
              nested: {events: [task.failed]}
          my-lab:
            enabled: false
        """
    )

    assert is_plugin_enabled("slack")
    assert not is_plugin_enabled("my-lab")
    assert is_plugin_enabled("unlisted")
    assert get_plugin_config("slack") == {
        "channel_id": "C42",
        "nested": {"events": ["task.failed"]},
    }
    assert get_plugin_config("my-lab") == {}
    assert get_plugin_config("unlisted") == {}


def test_plugin_config_is_a_deep_copy(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml("plugins: {slack: {config: {nested: {events: [a]}}}}\n")

    get_plugin_config("slack")["nested"]["events"].append("b")

    assert load_plugins_config().plugins["slack"].config == {"nested": {"events": ["a"]}}


def test_an_invalid_entry_names_the_setting(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml("plugins: {slack: {enabled: maybe}}\n")

    with pytest.raises(ValueError, match=r"plugins\.slack\.enabled"):
        load_plugins_config()


def test_a_disabled_registration_is_left_out_unless_asked_for(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_spec("on-lab"))
    register_plugin(_spec("off-lab"))

    assert [spec.id for spec in discover_plugins()] == ["on-lab"]
    assert [spec.id for spec in discover_plugins(include_disabled=True)] == ["off-lab", "on-lab"]
    assert get_plugin("off-lab") is None
    assert get_plugin("off-lab", include_disabled=True) is not None
    for iterate in (
        iter_hook_specs,
        iter_before_hook_specs,
        iter_route_specs,
        iter_agent_tool_specs,
        iter_exporter_specs,
    ):
        assert [spec.id for spec, _ in iterate()] == ["on-lab"]
        assert [spec.id for spec, _ in iterate(include_disabled=True)] == ["off-lab", "on-lab"]


def test_a_disabled_entry_point_is_never_loaded(plugin_env: PluginEnv) -> None:
    module = plugin_env.module(
        "broken_spec",
        """
        raise RuntimeError("must not be imported")
        """,
    )
    plugin_env.entry_points(**{"off-lab": f"{module}:PLUGIN"})
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")

    assert discover_plugins() == ()
    assert discover_plugins_with_errors() == ((), ())
    assert get_plugin("off-lab") is None
    assert f"{PACKAGE}.broken_spec" not in sys.modules

    _, errors = discover_plugins_with_errors(include_disabled=True)
    assert [error.plugin_id for error in errors] == ["off-lab"]


def test_new_iterators_return_each_spec_with_its_plugin(plugin_env: PluginEnv) -> None:
    spec = _spec("my-lab")
    register_plugin(spec)

    assert iter_before_hook_specs() == ((spec, spec.before_hooks[0]),)
    assert iter_route_specs() == ((spec, spec.routes[0]),)
    assert iter_agent_tool_specs() == ((spec, spec.agent_tools[0]),)
    assert iter_exporter_specs() == ((spec, spec.exporters[0]),)


def test_diagnostics_report_a_disabled_entry_point_without_importing_it(
    plugin_env: PluginEnv,
) -> None:
    module = plugin_env.module(
        "disabled_spec",
        """
        raise RuntimeError("must not be imported")
        """,
    )
    plugin_env.entry_points(**{"off-lab": f"{module}:PLUGIN"})
    plugin_env.plugins_yaml(
        "plugins: {off-lab: {enabled: false}, off-registered: {enabled: false}}\n"
    )
    register_plugin(_spec("on-lab"))
    register_plugin(_spec("off-registered"))

    report = collect_plugin_diagnostics()

    assert f"{PACKAGE}.disabled_spec" not in sys.modules
    plugins = {plugin.id: plugin for plugin in report.plugins}
    assert [plugin.id for plugin in report.plugins] == ["off-lab", "off-registered", "on-lab"]
    assert plugins["off-lab"].enabled is False
    assert (plugins["off-lab"].version, plugins["off-lab"].required_sdk_api_version) == (
        None,
        None,
    )
    assert "disabled_spec:PLUGIN" in plugins["off-lab"].origin
    assert plugins["off-registered"].enabled is False
    assert plugins["off-registered"].hooks == ("hook",)
    assert plugins["on-lab"].enabled is True
    assert not [issue for issue in report.issues if issue.code == "plugin_load_error"]


def test_diagnostics_keep_the_enabled_plugins_when_disabled_ones_cannot_be_listed(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_spec("on-lab"))

    def broken_metadata() -> None:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "secret-metadata")

    monkeypatch.setattr(
        "qdash.common.plugins.diagnostics.discover_disabled_plugins", broken_metadata
    )

    report = collect_plugin_diagnostics()

    assert [plugin.id for plugin in report.plugins] == ["on-lab"]
    [issue] = [issue for issue in report.issues if issue.code == "plugin_load_error"]
    assert "Disabled qdash.plugins plugins cannot be listed" in issue.message
    assert "secret-metadata" not in issue.message
