"""Diagnostics list plugin topologies and backend work pools without breaking on bad input."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.plugins import collect_plugin_diagnostics, format_plugin_list, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, BackendSpec, PluginSpec

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.qdash.common.plugins.conftest import PluginEnv


def _backend(name: str, resolver: Callable[[], Path | None] | None) -> BackendSpec:
    return BackendSpec(
        name=name,
        adapter=f"lab_{name}.adapter:Backend",
        manifest=BackendManifest(
            name=name, sdk_api_version=PLUGIN_SDK_API_VERSION, topologies_dir_resolver=resolver
        ),
    )


def _plugin(plugin_id: str, *backends: BackendSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        backends=backends,
    )


def _topology_dir(root: Path, *names: str) -> Path:
    root.mkdir(parents=True)
    for name in names:
        (root / name).write_text("id: x\n", encoding="utf-8")
    return root


def test_an_enabled_plugin_lists_the_topology_ids_its_manifests_ship(
    plugin_env: PluginEnv, tmp_path: Path
) -> None:
    first = _topology_dir(tmp_path / "first", "square-16.yaml", "square-16.yml", "README.md")
    second = _topology_dir(tmp_path / "second", "heavy-hex.yml", "square-16.yaml")
    (first / "nested.yaml").mkdir()
    register_plugin(
        _plugin("lab", _backend("first", lambda: first), _backend("second", lambda: second))
    )

    report = collect_plugin_diagnostics()

    [summary] = report.plugins
    assert summary.topologies == ("heavy-hex", "square-16")
    assert report.issues == ()
    assert "topologies: heavy-hex, square-16" in format_plugin_list(report)


def test_a_topology_file_that_escapes_its_directory_is_skipped_and_reported(
    plugin_env: PluginEnv, tmp_path: Path
) -> None:
    outside = _topology_dir(tmp_path / "outside", "secret.yaml")
    directory = _topology_dir(tmp_path / "lab", "inside.yaml")
    (directory / "escape.yaml").symlink_to(outside / "secret.yaml")
    (directory / "dangling.yaml").symlink_to(tmp_path / "missing.yaml")
    register_plugin(_plugin("lab", _backend("lab", lambda: directory)))

    report = collect_plugin_diagnostics()

    assert report.plugins[0].topologies == ("inside",)
    [issue] = report.issues
    assert (issue.severity, issue.code) == ("warning", "topology_outside_dir")
    assert "1 file(s)" in issue.message
    assert report.ok


def test_a_failing_resolver_or_missing_directory_is_a_warning_that_hides_nothing(
    plugin_env: PluginEnv, tmp_path: Path
) -> None:
    def broken() -> Path:
        msg = "token=lab-secret-value"
        raise RuntimeError(msg)

    healthy = _topology_dir(tmp_path / "healthy", "square-16.yaml")
    register_plugin(
        _plugin(
            "lab",
            _backend("broken", broken),
            _backend("gone", lambda: tmp_path / "gone"),
            _backend("healthy", lambda: healthy),
            _backend("none", lambda: None),
        )
    )

    report = collect_plugin_diagnostics()

    assert report.plugins[0].topologies == ("square-16",)
    issues = {issue.source: issue for issue in report.issues}
    assert sorted(issues) == [
        "qdash.plugins plugin 'lab' backend 'broken'",
        "qdash.plugins plugin 'lab' backend 'gone'",
    ]
    assert {issue.code for issue in issues.values()} == {"topologies_dir_error"}
    assert "lab-secret-value" not in str(report.to_dict())
    assert report.ok


def test_a_disabled_plugin_never_resolves_its_topologies(
    plugin_env: PluginEnv, tmp_path: Path
) -> None:
    calls: list[str] = []

    def resolver() -> Path:
        calls.append("called")
        return _topology_dir(tmp_path / "off", "square-16.yaml")

    plugin_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\n")
    register_plugin(_plugin("off-lab", _backend("off", resolver)))

    report = collect_plugin_diagnostics()

    [summary] = report.plugins
    assert not summary.enabled
    assert summary.topologies == ()
    assert calls == []


def test_the_config_summary_maps_each_configured_backend_to_its_work_pool(
    plugin_env: PluginEnv,
) -> None:
    plugin_env.plugins_yaml(
        """
        default_backend: fast
        backends:
          fast: {work_pool: fast-pool}
          slow: {}
        """
    )

    report = collect_plugin_diagnostics()

    assert report.config.default_backend == "fast"
    assert report.config.backend_work_pools == {"fast": "fast-pool", "slow": "user-flows-pool"}
    assert report.config.default_work_pool == "user-flows-pool"
    assert "work pools: fast=fast-pool, slow=user-flows-pool" in format_plugin_list(report)


def test_an_unreadable_plugins_yaml_reports_no_work_pools(plugin_env: PluginEnv) -> None:
    plugin_env.plugins_yaml("- not a mapping\n")

    report = collect_plugin_diagnostics()

    assert report.config.load_error is not None
    assert report.config.backend_work_pools == {}
