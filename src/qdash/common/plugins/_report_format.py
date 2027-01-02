"""Render a plugin diagnostics report for a terminal (``python -m qdash.common.plugins``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.plugins.registry import PLUGIN_ENTRY_POINT_GROUP

if TYPE_CHECKING:
    from qdash.common.plugins.diagnostics import PluginDiagnosticsReport

__all__ = ["format_plugin_doctor", "format_plugin_list"]

_LOAD_FAILURE_CODES = frozenset({"plugin_load_error", "incompatible_plugin"})


def _names(values: tuple[str, ...]) -> str:
    return ", ".join(values) if values else "-"


def format_plugin_list(report: PluginDiagnosticsReport) -> str:
    """Render the plugin setup of ``report`` for a terminal."""
    config = report.config
    lines = [f"Plugin SDK API: {report.installed_sdk_api_version}", "", "plugins.yaml:"]
    if config.load_error is not None:
        lines.append(f"  cannot be loaded: {config.load_error}")
    else:
        lines.append(f"  default backend: {config.default_backend or '-'}")
        lines.append(f"  backends: {_names(config.configured_backends)}")
        pools = tuple(f"{name}={pool}" for name, pool in config.backend_work_pools.items())
        lines.append(f"  work pools: {_names(pools)}")
    lines += ["", f"{PLUGIN_ENTRY_POINT_GROUP} plugins:"]
    described = {plugin.origin for plugin in report.plugins}
    load_issues = [issue for issue in report.issues if issue.code in _LOAD_FAILURE_CODES]
    failures = [issue for issue in load_issues if issue.source not in described]
    if not report.plugins and not failures:
        lines.append("  (none)")
    for plugin in report.plugins:
        state = "" if plugin.status == "enabled" else f" [{plugin.status}]"
        lines.append(
            f"  {plugin.id} {plugin.version or '-'} ({plugin.name}), SDK API "
            f"{plugin.required_sdk_api_version or '-'}{state}"
        )
        lines.append(f"    origin: {plugin.origin}")
        # A plugin whose spec did not load has no version and no contributions to list.
        if plugin.status in ("incompatible", "unavailable", "failed") and plugin.version is None:
            lines.extend(
                f"    cannot be loaded: {issue.message}"
                for issue in load_issues
                if issue.source == plugin.origin
            )
            if plugin.missing_dependencies:
                lines.append(f"    missing dependencies: {_names(plugin.missing_dependencies)}")
            continue
        lines.append(f"    backends: {_names(plugin.backends)}")
        lines.append(f"    tasks for: {_names(plugin.tasks)}")
        lines.append(f"    target planners: {_names(plugin.target_planners)}")
        lines.append(f"    scheduling policies: {_names(plugin.scheduling_policies)}")
        lines.append(f"    hooks: {_names(plugin.hooks)}")
        lines.append(f"    before-hooks: {_names(plugin.before_hooks)}")
        lines.append(f"    routes: {_names(plugin.routes)}")
        lines.append(f"    agent tools: {_names(plugin.agent_tools)}")
        lines.append(f"    exporters: {_names(plugin.exporters)}")
        lines.append(f"    knowledge: {_names(plugin.knowledge)}")
        lines.append(f"    topologies: {_names(plugin.topologies)}")
        capabilities = tuple(
            f"{backend}={'+'.join(names)}"
            for backend, names in plugin.capabilities.items()
            if names
        )
        if capabilities:
            lines.append(f"    capabilities: {_names(capabilities)}")
        if plugin.missing_dependencies:
            lines.append(f"    missing dependencies: {_names(plugin.missing_dependencies)}")
        lines.extend(f"    warning: {warning}" for warning in plugin.warnings)
    for failure in failures:
        lines.append(f"  cannot be loaded: {failure.message}")
        lines.append(f"    origin: {failure.source}")
    return "\n".join(lines) + "\n"


def format_plugin_doctor(report: PluginDiagnosticsReport) -> str:
    """Render the issues of ``report``, then a one-line verdict, for a terminal."""
    errors = [issue for issue in report.issues if issue.severity == "error"]
    warnings = [issue for issue in report.issues if issue.severity == "warning"]
    lines = [
        (
            f"Plugin SDK API {report.installed_sdk_api_version}: {len(report.plugins)} "
            "qdash.plugins plugin(s)"
        )
    ]
    lines.extend(
        f"{issue.severity.upper()} [{issue.code}] {issue.message}" for issue in [*errors, *warnings]
    )
    verdict = "OK" if report.ok else "FAILED"
    lines.append(f"{verdict}: {len(errors)} error(s), {len(warnings)} warning(s)")
    return "\n".join(lines) + "\n"
