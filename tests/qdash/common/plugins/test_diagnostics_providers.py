"""Diagnostics load no plugin without plugins.yaml and report backends a disabled plugin owes."""

from __future__ import annotations

from importlib.metadata import EntryPoint
from typing import TYPE_CHECKING

import pytest

from qdash.common.plugins import collect_plugin_diagnostics, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, BackendSpec, PluginSpec

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.plugins.diagnostics import PluginDiagnosticsReport
    from tests.qdash.common.plugins.conftest import PluginEnv


@pytest.fixture(autouse=True)
def _no_default_backend_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)


def _lab(plugin_id: str, *backends: BackendSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        backends=backends,
    )


def _qubex() -> PluginSpec:
    return _lab("qubex", BackendSpec(name="qubex", adapter="lab.qubex:Backend"))


def _emulator() -> PluginSpec:
    manifest = BackendManifest(name="qubex_emulator", inherits_tasks_from="qubex")
    backend = BackendSpec(name="qubex_emulator", adapter="lab.emulator:Backend", manifest=manifest)
    return _lab("qubex_emulator", backend)


def _issues(report: PluginDiagnosticsReport, code: str) -> list[str]:
    return [issue.message for issue in report.issues if issue.code == code]


def test_an_unreadable_plugins_yaml_loads_no_plugin(
    plugin_env: PluginEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plugin plugins.yaml may disable is neither imported nor built while it is unreadable."""
    marker = tmp_path / "imported"
    module = plugin_env.module(
        "disabled_lab",
        f"""
        from pathlib import Path

        Path({str(marker)!r}).write_text("imported")


        def build():
            Path({str(marker)!r}).write_text("built")
            raise AssertionError("the factory of a disabled plugin ran")
        """,
    )
    plugin_env.entry_points(disabled_lab=f"{module}:build")
    plugin_env.plugins_yaml("plugins: {disabled_lab: {enabled: false}}\nbackends: [broken]\n")

    def refuse_load(self: EntryPoint) -> object:
        msg = f"entry point {self.name} was loaded"
        raise AssertionError(msg)

    monkeypatch.setattr(EntryPoint, "load", refuse_load)

    report = collect_plugin_diagnostics(check_modules=True)

    assert not marker.exists()
    assert [issue.code for issue in report.issues] == ["plugins_config_error"]
    assert report.plugins == ()
    assert report.config.load_error is not None
    assert report.to_dict()["ok"] is False


def test_a_disabled_lender_is_an_error_for_the_backend_that_inherits_from_it(
    plugin_env: PluginEnv,
) -> None:
    register_plugin(_qubex())
    register_plugin(_emulator())
    plugin_env.plugins_yaml(
        """
        default_backend: qubex_emulator
        plugins: {qubex: {enabled: false}}
        backends: {qubex: {}, qubex_emulator: {}}
        """
    )

    report = collect_plugin_diagnostics()

    [message] = _issues(report, "task_lender_missing")
    assert "'qubex_emulator' inherits its tasks from backend 'qubex'" in message
    assert "plugin 'qubex', which provides it, is disabled" in message
    assert "Using 'qubex_emulator' needs 'qubex' as well: enable plugin 'qubex'" in message
    assert not report.ok


def test_a_disabled_lender_entry_point_is_reported_without_loading_it(
    plugin_env: PluginEnv,
) -> None:
    """A disabled entry point is never loaded, so its id stands for the backend it provides."""
    plugin_env.entry_points(qubex="qdash_test_platform_plugins.never_loaded:PLUGIN")
    register_plugin(_emulator())
    plugin_env.plugins_yaml("plugins: {qubex: {enabled: false}}\nbackends: {}\n")

    report = collect_plugin_diagnostics()

    [message] = _issues(report, "task_lender_missing")
    assert "enable plugin 'qubex'" in message


def test_a_missing_lender_is_an_error_too(plugin_env: PluginEnv) -> None:
    register_plugin(_emulator())

    report = collect_plugin_diagnostics()

    [message] = _issues(report, "task_lender_missing")
    assert "no enabled qdash.plugins plugin provides it" in message
    assert "install the plugin that provides 'qubex'" in message


@pytest.mark.parametrize(
    "plugins_yaml",
    [
        "backends: {}\n",
        # An adapter in plugins.yaml provides the lender without its plugin.
        "plugins: {qubex: {enabled: false}}\nbackends: {qubex: {adapter: 'lab.own:Backend'}}\n",
    ],
)
def test_an_available_lender_is_not_reported(plugin_env: PluginEnv, plugins_yaml: str) -> None:
    register_plugin(_qubex())
    register_plugin(_emulator())
    plugin_env.plugins_yaml(plugins_yaml)

    report = collect_plugin_diagnostics()

    assert _issues(report, "task_lender_missing") == []


@pytest.mark.parametrize("from_env", [False, True])
def test_a_default_backend_whose_plugin_is_disabled_is_an_error(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch, *, from_env: bool
) -> None:
    register_plugin(_qubex())
    register_plugin(_lab("other", BackendSpec(name="other_lab", adapter="lab.other:Backend")))
    if from_env:
        monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
        default = "default_backend: other_lab\n"
    else:
        default = "default_backend: qubex\n"
    plugin_env.plugins_yaml(f"{default}plugins: {{qubex: {{enabled: false}}}}\nbackends: {{}}\n")

    report = collect_plugin_diagnostics()

    [message] = _issues(report, "default_backend_provider_disabled")
    assert "Default backend 'qubex' comes from plugin 'qubex'" in message
    assert "Enable plugin 'qubex'" in message
    assert not report.ok


def test_a_disabled_entry_point_named_after_the_default_backend_is_an_error(
    plugin_env: PluginEnv,
) -> None:
    plugin_env.entry_points(qubex="qdash_test_platform_plugins.never_loaded:PLUGIN")
    plugin_env.plugins_yaml(
        "default_backend: qubex\nplugins: {qubex: {enabled: false}}\nbackends: {qubex: {}}\n"
    )

    report = collect_plugin_diagnostics()

    assert len(_issues(report, "default_backend_provider_disabled")) == 1


_ADAPTER_PROVIDES_DISABLED_BACKEND_YAML = (
    "default_backend: qubex\nplugins: {qubex: {enabled: false}}\n"
    "backends: {qubex: {adapter: 'lab.own:Backend'}}\n"
)


@pytest.mark.parametrize(
    "plugins_yaml",
    [
        # A lightweight image without the backend's plugin: nothing turned it off.
        "default_backend: qubex\nbackends: {qubex: {}}\n",
        # An adapter in plugins.yaml provides the backend.
        _ADAPTER_PROVIDES_DISABLED_BACKEND_YAML,
        # Another plugin is disabled, not the default backend's.
        "default_backend: qubex\nplugins: {other: {enabled: false}}\nbackends: {qubex: {}}\n",
    ],
)
def test_a_default_backend_without_a_disabled_provider_is_not_an_error(
    plugin_env: PluginEnv, plugins_yaml: str
) -> None:
    plugin_env.plugins_yaml(plugins_yaml)

    report = collect_plugin_diagnostics()

    assert _issues(report, "default_backend_provider_disabled") == []
