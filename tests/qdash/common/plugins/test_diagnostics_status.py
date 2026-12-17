"""Diagnostics classify every installed plugin and say why QDash does not use one."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from importlib.metadata import EntryPoint
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from qdash.common.plugins import (
    PluginImportError,
    clear_plugin_registry_cache,
    collect_plugin_diagnostics,
    discover_plugins_with_errors,
    format_plugin_list,
    register_plugin,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.common.plugins.registry import plugin_distribution_version
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendCapability,
    BackendManifest,
    BackendSpec,
    PluginSpec,
    TaskSpec,
)

if TYPE_CHECKING:
    from qdash.common.plugins.diagnostics import PluginSummary
    from tests.qdash.common.plugins.conftest import PluginEnv

# Stands in for a token an exception message or a module name might carry.
CONFIG_VALUE = "token-9c1e-do-not-print"


@dataclass(frozen=True)
class FluxTuning(BackendCapability):
    """A capability a lab declares on its manifest."""


@dataclass(frozen=True)
class FastReset(BackendCapability):
    """A second capability."""


PLUGINS = f"""
from qdash.plugin_sdk import BackendManifest, BackendSpec, PluginSpec


def spec(plugin_id, sdk_api_version):
    return PluginSpec(
        id=plugin_id, name=plugin_id, version="3.1.0", sdk_api_version=sdk_api_version
    )


FUTURE_MAJOR = spec("future-major", "2.0.0")
FUTURE_MINOR = spec("future-minor", "1.99.0")
HEALTHY = spec("healthy", "1.0.0")


def raises_secret():
    raise RuntimeError("{CONFIG_VALUE}")


def missing_dependency():
    raise ModuleNotFoundError("{CONFIG_VALUE}", name="lab_vendor_driver")


def unsafe_module_name():
    raise ModuleNotFoundError("{CONFIG_VALUE}", name="https://{CONFIG_VALUE}")


def malformed_version():
    return spec("malformed", "https://{CONFIG_VALUE}")


def _skipped_validation():
    # A frozen spec changed after __post_init__, so the registry's own check must catch it.
    malformed = spec("malformed", "1.0.0")
    object.__setattr__(malformed, "sdk_api_version", "1.0.0+{CONFIG_VALUE}")
    return malformed


SKIPPED_VALIDATION = _skipped_validation()
"""


def _install(plugin_env: PluginEnv, **targets: str) -> str:
    module = plugin_env.module("status_plugins", PLUGINS)
    plugin_env.entry_points(**{name: f"{module}:{target}" for name, target in targets.items()})
    return module


@dataclass(frozen=True)
class _DistributedEntryPoint:
    """An entry point with distribution metadata, as an installed package publishes it."""

    name: str
    value: str
    dist: SimpleNamespace

    def load(self) -> object:
        return EntryPoint(name=self.name, value=self.value, group="qdash.plugins").load()


def _summaries(*, check_modules: bool = False) -> dict[str, PluginSummary]:
    report = collect_plugin_diagnostics(check_modules=check_modules)
    return {plugin.id: plugin for plugin in report.plugins}


def _lab(plugin_id: str, *backends: BackendSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        backends=backends,
    )


def test_an_incompatible_plugin_is_listed_with_its_required_contract(
    plugin_env: PluginEnv,
) -> None:
    _install(plugin_env, healthy="HEALTHY", **{"future-major": "FUTURE_MAJOR"})

    report = collect_plugin_diagnostics()

    summaries = {plugin.id: plugin for plugin in report.plugins}
    future = summaries["future-major"]
    assert (future.status, future.compatibility_status, future.enabled) == (
        "incompatible",
        "incompatible",
        False,
    )
    # The spec loaded before the version check refused it, so only its contract is reported.
    assert (future.version, future.required_sdk_api_version) == (None, "2.0.0")
    assert summaries["healthy"].status == "enabled"
    [issue] = [issue for issue in report.issues if issue.code == "incompatible_plugin"]
    assert issue.severity == "error"
    assert "requires qdash-plugin-sdk API 2.0.0" in issue.message
    assert f"provides API {PLUGIN_SDK_API_VERSION}" in issue.message
    assert "Install a release of the plugin built for API 1.x" in issue.message
    assert not report.ok
    assert "  future-major - (future-major), SDK API 2.0.0 [incompatible]" in format_plugin_list(
        report
    )


def test_a_load_error_records_the_contract_and_distribution_version(
    plugin_env: PluginEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _install(plugin_env, **{"future-minor": "FUTURE_MINOR"})
    published = _DistributedEntryPoint(
        name="future-minor",
        value=f"{module}:FUTURE_MINOR",
        dist=SimpleNamespace(name="lab-future", version="4.2.0"),
    )
    monkeypatch.setattr(plugin_registry, "entry_points", lambda **_: (published,))
    clear_plugin_registry_cache()

    _, [failure] = discover_plugins_with_errors()
    summary = _summaries()["future-minor"]

    assert failure.required_sdk_api_version == "1.99.0"
    assert failure.distribution_version == "4.2.0"
    assert plugin_distribution_version("future-minor") == "4.2.0"
    assert (summary.distribution_version, summary.version) == ("4.2.0", None)


def test_a_registered_plugin_has_no_distribution_version(plugin_env: PluginEnv) -> None:
    register_plugin(_lab("in-process"))

    assert plugin_distribution_version("in-process") is None
    assert plugin_distribution_version("not-installed") is None
    [summary] = _summaries().values()
    assert (summary.version, summary.distribution_version) == ("1.0.0", None)


def test_a_missing_dependency_makes_a_plugin_unavailable(plugin_env: PluginEnv) -> None:
    _install(plugin_env, vendor="missing_dependency")

    _, [failure] = discover_plugins_with_errors()
    report = collect_plugin_diagnostics()

    assert isinstance(failure.error, PluginImportError)
    assert failure.error.missing_module == "lab_vendor_driver"
    [vendor] = report.plugins
    assert (vendor.status, vendor.compatibility_status) == ("unavailable", "unknown")
    assert vendor.missing_dependencies == ("lab_vendor_driver",)
    [issue] = report.issues
    assert issue.code == "plugin_load_error"
    listing = format_plugin_list(report)
    assert "[unavailable]" in listing
    assert "missing dependencies: lab_vendor_driver" in listing


@pytest.mark.parametrize("target", ["raises_secret", "unsafe_module_name"])
def test_any_other_load_failure_is_failed_and_quotes_no_value(
    plugin_env: PluginEnv, target: str
) -> None:
    _install(plugin_env, broken=target)

    _, [failure] = discover_plugins_with_errors()
    report = collect_plugin_diagnostics()

    assert isinstance(failure.error, PluginImportError)
    assert failure.error.missing_module is None
    [broken] = report.plugins
    assert (broken.status, broken.compatibility_status, broken.enabled) == (
        "failed",
        "unknown",
        False,
    )
    assert broken.missing_dependencies == ()
    assert [issue.code for issue in report.issues] == ["plugin_load_error"]
    for text in (json.dumps(report.to_dict()), format_plugin_list(report), str(failure.error)):
        assert CONFIG_VALUE not in text


def test_an_enabled_plugin_lists_its_backend_capabilities(plugin_env: PluginEnv) -> None:
    capable = BackendManifest(
        name="capable_lab",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        capabilities=(FluxTuning(), FastReset()),
    )
    register_plugin(
        _lab(
            "capable",
            BackendSpec(name="capable_lab", adapter="a.b:C", manifest=capable),
            BackendSpec(name="bare_lab", adapter="a.b:D"),
        )
    )

    report = collect_plugin_diagnostics()

    [summary] = report.plugins
    assert summary.capabilities == {"capable_lab": ("FluxTuning", "FastReset")}
    assert summary.warnings == ()
    assert "capabilities: capable_lab=FluxTuning+FastReset" in format_plugin_list(report)


def test_a_manifest_without_a_contract_version_is_covered_by_its_spec(
    plugin_env: PluginEnv,
) -> None:
    manifest = BackendManifest(name="plain_lab")
    register_plugin(
        _lab("plain", BackendSpec(name="plain_lab", adapter="a.b:C", manifest=manifest))
    )

    report = collect_plugin_diagnostics()

    assert report.issues == ()
    [summary] = report.plugins
    assert (summary.status, summary.required_sdk_api_version) == (
        "enabled",
        PLUGIN_SDK_API_VERSION,
    )
    assert summary.warnings == ()


def test_a_warning_about_a_plugin_is_listed_on_it(plugin_env: PluginEnv) -> None:
    register_plugin(
        PluginSpec(
            id="orphan",
            name="orphan",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            tasks=(TaskSpec(backend="nowhere_lab", modules=("lab.tasks",)),),
        )
    )
    register_plugin(_lab("other"))

    report = collect_plugin_diagnostics()

    [issue] = report.issues
    assert (issue.severity, issue.code) == ("warning", "task_backend_missing")
    summaries = {plugin.id: plugin for plugin in report.plugins}
    assert summaries["orphan"].warnings == (issue.message,)
    assert summaries["other"].warnings == ()
    assert f"warning: {issue.message}" in format_plugin_list(report)


def test_a_manifest_pinning_a_newer_contract_makes_its_plugin_incompatible(
    plugin_env: PluginEnv,
) -> None:
    manifest = BackendManifest(name="future_lab", sdk_api_version="1.99.0")
    register_plugin(
        _lab("future", BackendSpec(name="future_lab", adapter="a.b:C", manifest=manifest))
    )

    [summary] = collect_plugin_diagnostics().plugins

    assert (summary.status, summary.compatibility_status) == ("incompatible", "incompatible")
    # Its spec loaded, so the summary keeps its version and contributions.
    assert (summary.version, summary.backends) == ("1.0.0", ("future_lab",))
    assert not summary.enabled


def test_a_module_the_plugin_names_but_cannot_find_makes_it_unavailable(
    plugin_env: PluginEnv,
) -> None:
    register_plugin(_lab("ghost", BackendSpec(name="ghost_lab", adapter="lab_ghost_pkg.mod:B")))
    register_plugin(_lab("other"))

    unchecked = _summaries()
    checked = _summaries(check_modules=True)

    assert unchecked["ghost"].status == "enabled"
    assert (checked["ghost"].status, checked["ghost"].missing_dependencies) == (
        "unavailable",
        ("lab_ghost_pkg.mod",),
    )
    assert checked["other"].status == "enabled"


def test_disabled_plugins_are_disabled_whether_or_not_they_loaded(plugin_env: PluginEnv) -> None:
    _install(plugin_env, healthy="HEALTHY")
    plugin_env.plugins_yaml("plugins: {healthy: {enabled: false}, in-process: {enabled: false}}\n")
    register_plugin(_lab("in-process"))

    summaries = _summaries()

    claim, spec = summaries["healthy"], summaries["in-process"]
    assert (claim.status, claim.compatibility_status, claim.enabled) == (
        "disabled",
        "unknown",
        False,
    )
    assert (claim.version, claim.required_sdk_api_version) == (None, None)
    assert (spec.status, spec.compatibility_status, spec.enabled) == (
        "disabled",
        "compatible",
        False,
    )


@pytest.mark.parametrize("target", ["malformed_version", "SKIPPED_VALIDATION"])
def test_a_malformed_contract_version_is_incompatible_and_never_reported(
    plugin_env: PluginEnv, caplog: pytest.LogCaptureFixture, target: str
) -> None:
    _install(plugin_env, malformed=target)

    with caplog.at_level(logging.WARNING):
        _, [failure] = discover_plugins_with_errors()
        report = collect_plugin_diagnostics()

    [malformed] = report.plugins
    assert (
        malformed.status,
        malformed.compatibility_status,
        malformed.required_sdk_api_version,
    ) == ("incompatible", "incompatible", None)
    assert failure.required_sdk_api_version is None
    [issue] = [issue for issue in report.issues if issue.code == "incompatible_plugin"]
    assert "declares a malformed qdash-plugin-sdk API version" in issue.message
    for text in (
        repr(malformed),
        json.dumps(report.to_dict()),
        issue.message,
        format_plugin_list(report),
        str(failure.error),
        caplog.text,
    ):
        assert CONFIG_VALUE not in text
