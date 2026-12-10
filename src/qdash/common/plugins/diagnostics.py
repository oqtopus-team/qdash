"""Inspect the installed plugins and report what would fail when QDash loads them.

:func:`collect_plugin_diagnostics` gathers, without running any plugin's backend, task, or
hook code:

- the plugin contract version this QDash provides;
- ``config/app/plugins.yaml``: the default backend and the configured backends;
- every ``qdash.plugins`` plugin, loading each spec on its own so one broken plugin does not
  hide the others.

It then reports the problems the subsystem registries would raise at run time, such as two
plugins claiming one backend, and, with ``check_modules=True``, every module path a plugin or
``plugins.yaml`` names that cannot be found. Module paths are resolved the way the task
catalog resolves them: only the top-level package goes through
``importlib.util.find_spec``, and the rest of the dotted name is looked up on the file
system, so no plugin module is executed.

``python -m qdash.common.plugins`` prints the report; see ``__main__.py``. This module is
imported by the API and the worker, so it depends on nothing but the plugin SDK, the plugin
registry, and the deployment configuration.
"""

from __future__ import annotations

import dataclasses
import importlib.machinery
import importlib.util
import keyword
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.common.config.plugins import (
    BackendDefinition,
    get_default_backend,
    load_plugins_config,
)
from qdash.common.plugins.registry import (
    PLUGIN_ENTRY_POINT_GROUP,
    discover_plugins_with_errors,
    plugin_source,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginSpec,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DiagnosticIssue",
    "PluginDiagnosticsReport",
    "PluginSummary",
    "PluginsConfigSummary",
    "collect_plugin_diagnostics",
    "format_plugin_doctor",
    "format_plugin_list",
]

_BUILTIN_SCHEDULERS: Final = frozenset(
    {ResourceConflictOneQubitScheduler.name, ResourceConflictTwoQubitScheduler.name}
)

_MODULE_SUFFIXES: Final = tuple(importlib.machinery.all_suffixes())

Severity = Literal["error", "warning"]


def _as_dict(value: object) -> dict[str, Any]:
    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        msg = f"Expected a dataclass instance, got {type(value).__name__}"
        raise TypeError(msg)
    return dataclasses.asdict(value)


@dataclass(frozen=True)
class DiagnosticIssue:
    """One problem the diagnostics found; ``error`` fails ``doctor``, ``warning`` does not."""

    severity: Severity
    code: str
    message: str
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the issue as JSON-serializable data."""
        return _as_dict(self)


@dataclass(frozen=True)
class PluginSummary:
    """A ``qdash.plugins`` plugin that loaded, with the names it contributes."""

    id: str
    name: str
    version: str
    sdk_api_version: str
    origin: str
    backends: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    schedulers: tuple[str, ...] = ()
    hooks: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return the summary as JSON-serializable data."""
        return _as_dict(self)


@dataclass(frozen=True)
class PluginsConfigSummary:
    """What ``config/app/plugins.yaml`` configures, or why it could not be read."""

    default_backend: str = ""
    configured_backends: tuple[str, ...] = ()
    load_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the summary as JSON-serializable data."""
        return _as_dict(self)


@dataclass(frozen=True)
class PluginDiagnosticsReport:
    """Everything :func:`collect_plugin_diagnostics` found."""

    sdk_api_version: str
    config: PluginsConfigSummary
    plugins: tuple[PluginSummary, ...] = ()
    issues: tuple[DiagnosticIssue, ...] = ()

    @property
    def ok(self) -> bool:
        """Whether no issue is an error."""
        return not any(issue.severity == "error" for issue in self.issues)

    def to_dict(self) -> dict[str, Any]:
        """Return the report, with ``ok``, as JSON-serializable data."""
        return {"ok": self.ok, **_as_dict(self)}


@dataclass(frozen=True)
class _ModuleRef:
    """A module path a plugin names: a ``"<module>:<attribute>"`` reference or a module."""

    value: str
    source: str
    kind: Literal["reference", "module"]


def _summarize_config(
    issues: list[DiagnosticIssue],
) -> tuple[PluginsConfigSummary, Mapping[str, BackendDefinition]]:
    """Return the ``plugins.yaml`` summary and its backend definitions (empty on failure)."""
    try:
        config = load_plugins_config()
        default_backend = get_default_backend()
    except Exception as error:
        message = f"config/app/plugins.yaml cannot be loaded: {error}"
        issues.append(DiagnosticIssue("error", "plugins_config_error", message, "plugins.yaml"))
        no_definitions: dict[str, BackendDefinition] = {}
        return PluginsConfigSummary(load_error=str(error)), no_definitions
    summary = PluginsConfigSummary(
        default_backend=default_backend, configured_backends=tuple(config.backends)
    )
    return summary, config.backends


def _summarize_plugin(spec: PluginSpec) -> PluginSummary:
    return PluginSummary(
        id=spec.id,
        name=spec.name,
        version=spec.version,
        sdk_api_version=spec.sdk_api_version,
        origin=plugin_source(spec.id),
        backends=tuple(backend.name for backend in spec.backends),
        tasks=tuple(tasks.backend for tasks in spec.tasks),
        schedulers=tuple(scheduler.name for scheduler in spec.schedulers),
        hooks=tuple(hook.name for hook in spec.hooks),
    )


def _report_duplicates(
    issues: list[DiagnosticIssue], code: str, kind: str, claims: dict[str, list[str]]
) -> None:
    for name in sorted(claims):
        sources = claims[name]
        if len(sources) > 1:
            listed = "; ".join(sources)
            message = f"{kind} {name!r} is claimed by several sources: {listed}"
            issues.append(DiagnosticIssue("error", code, message, sources[0]))


def _check_consistency(
    issues: list[DiagnosticIssue],
    config: PluginsConfigSummary,
    definitions: Mapping[str, BackendDefinition],
    specs: tuple[PluginSpec, ...],
) -> None:
    if (
        config.load_error is None
        and config.default_backend
        and config.default_backend not in config.configured_backends
    ):
        message = (
            f"Default backend {config.default_backend!r} is not configured under backends in "
            "config/app/plugins.yaml"
        )
        issues.append(
            DiagnosticIssue("warning", "default_backend_unconfigured", message, "plugins.yaml")
        )

    backends: defaultdict[str, list[str]] = defaultdict(list)
    manifests: defaultdict[str, list[str]] = defaultdict(list)
    schedulers: defaultdict[str, list[str]] = defaultdict(list)
    for spec in specs:
        origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
        for backend in spec.backends:
            backends[backend.name].append(origin)
            if backend.manifest is not None:
                manifests[backend.name].append(origin)
        for scheduler in spec.schedulers:
            schedulers[scheduler.name].append(origin)
    for name in _BUILTIN_SCHEDULERS & schedulers.keys():
        schedulers[name].insert(0, "built-in scheduler")
    _report_duplicates(issues, "duplicate_backend", "Backend", backends)
    _report_duplicates(issues, "duplicate_manifest", "Backend manifest", manifests)
    _report_duplicates(issues, "duplicate_scheduler", "Scheduler plugin", schedulers)

    for name, definition in definitions.items():
        if definition.adapter is None and name not in backends:
            message = (
                f"Backend {name!r} is configured in config/app/plugins.yaml without an adapter, "
                "and no qdash.plugins plugin provides it"
            )
            issues.append(
                DiagnosticIssue("warning", "backend_provider_missing", message, "plugins.yaml")
            )

    for spec in specs:
        for tasks in spec.tasks:
            if tasks.backend not in backends and tasks.backend not in definitions:
                origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
                message = (
                    f"{origin} adds tasks to backend {tasks.backend!r}, which no qdash.plugins "
                    "plugin provides and config/app/plugins.yaml does not configure"
                )
                issues.append(DiagnosticIssue("warning", "task_backend_missing", message, origin))


def _module_refs(
    specs: tuple[PluginSpec, ...], definitions: Mapping[str, BackendDefinition]
) -> list[_ModuleRef]:
    refs: list[_ModuleRef] = []
    for spec in specs:
        origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
        for backend in spec.backends:
            source = f"{origin} backend {backend.name!r}"
            refs.append(_ModuleRef(backend.adapter, f"{source} adapter", "reference"))
            refs.extend(
                _ModuleRef(module, f"{source} task module", "module")
                for module in backend.task_modules
            )
        refs.extend(
            _ModuleRef(module, f"{origin} tasks for backend {tasks.backend!r}", "module")
            for tasks in spec.tasks
            for module in tasks.modules
        )
        refs.extend(
            _ModuleRef(scheduler.target, f"{origin} scheduler {scheduler.name!r}", "reference")
            for scheduler in spec.schedulers
        )
        refs.extend(
            _ModuleRef(hook.target, f"{origin} hook {hook.name!r}", "reference")
            for hook in spec.hooks
        )
    for name, definition in definitions.items():
        source = f"plugins.yaml backend {name!r}"
        if definition.adapter is not None:
            refs.append(_ModuleRef(definition.adapter, f"{source} adapter", "reference"))
        refs.extend(
            _ModuleRef(module, f"{source} task module", "module")
            for module in definition.task_modules
        )
    return refs


def _is_dotted_identifier(path: str) -> bool:
    return bool(path) and all(
        part.isidentifier() and not keyword.iskeyword(part) for part in path.split(".")
    )


def _referenced_module(ref: _ModuleRef) -> str | None:
    """Return the module ``ref`` names, or ``None`` when ``ref`` is malformed for its kind."""
    if ref.kind == "module":
        return ref.value if _is_dotted_identifier(ref.value) else None
    module, sep, attribute = ref.value.partition(":")
    if not sep or not _is_dotted_identifier(module) or not _is_dotted_identifier(attribute):
        return None
    return module


class _Unknown(Exception):
    """A search location is neither a directory nor a zip archive, so nothing is decided."""


def _zip_location(location: str) -> tuple[zipfile.ZipFile, str] | None:
    """Open the zip archive holding ``location`` and return it with the path inside it."""
    path = Path(location)
    for archive in (path, *path.parents):
        if archive.is_file():
            if not zipfile.is_zipfile(archive):
                return None
            inner = path.relative_to(archive).as_posix()
            return zipfile.ZipFile(archive), "" if inner == "." else inner
    return None


_Kind = Literal["package", "module", "namespace", "missing"]


def _kind_in_zip(location: str, part: str) -> _Kind:
    opened = _zip_location(location)
    if opened is None:
        raise _Unknown(location)
    archive, inner = opened
    prefix = f"{inner}/{part}" if inner else part
    with archive:
        names = set(archive.namelist())
    if names & {f"{prefix}/__init__.py", f"{prefix}/__init__.pyc"}:
        return "package"
    if names & {f"{prefix}.py", f"{prefix}.pyc"}:
        return "module"
    if any(name.startswith(f"{prefix}/") for name in names):
        return "namespace"
    return "missing"


def _kind_in_directory(base: Path, part: str) -> _Kind:
    directory = base / part
    if (directory / "__init__.py").is_file():
        return "package"
    if any((base / f"{part}{suffix}").is_file() for suffix in _MODULE_SUFFIXES):
        return "module"
    if directory.is_dir():
        return "namespace"
    return "missing"


def _child_exists(locations: list[str], part: str) -> list[str] | bool:
    """Resolve submodule ``part`` across a package's locations, as the path finder does.

    Returns the search locations of a package, ``True`` for a plain module, and ``False``
    when no location holds ``part``. A location inside a zip archive is read from the
    archive's listing, without importing anything from it.

    Raises:
        _Unknown: A location is neither a directory nor inside a zip archive.
    """
    portions: list[str] = []
    for location in locations:
        base = Path(location)
        kind = _kind_in_directory(base, part) if base.is_dir() else _kind_in_zip(location, part)
        child = f"{location}/{part}"
        if kind == "package":
            return [child]
        if kind == "module":
            return True
        if kind == "namespace":
            portions.append(child)
    return portions or False


def _module_is_resolvable(module: str) -> bool:
    """Whether ``module`` can be found, importing at most its top-level package's finder.

    A package served from a location that is neither a directory nor a zip archive, such as
    one of a custom importer, is assumed to hold its submodules.
    """
    top_level, *rest = module.split(".")
    try:
        spec = importlib.util.find_spec(top_level)
    except (ImportError, ValueError):
        return False
    if spec is None:
        return False
    if not rest:
        return True
    if spec.submodule_search_locations is None:
        return False
    locations = [str(location) for location in spec.submodule_search_locations]
    try:
        for depth, part in enumerate(rest):
            child = _child_exists(locations, part)
            if child is False:
                return False
            if child is True:
                return depth == len(rest) - 1
            locations = child
    except (_Unknown, OSError, zipfile.BadZipFile):
        return True
    return True


def _check_modules(issues: list[DiagnosticIssue], refs: list[_ModuleRef]) -> None:
    for ref in refs:
        module = _referenced_module(ref)
        if module is None:
            expected = (
                "'<module.path>:<attribute>'" if ref.kind == "reference" else "a dotted module path"
            )
            message = f"{ref.source} names {ref.value!r}, which is not {expected}"
            issues.append(DiagnosticIssue("error", "invalid_reference", message, ref.source))
        elif not _module_is_resolvable(module):
            message = f"Module {module!r} named by {ref.source} cannot be found"
            issues.append(DiagnosticIssue("error", "module_not_found", message, ref.source))


def collect_plugin_diagnostics(*, check_modules: bool = False) -> PluginDiagnosticsReport:
    """Collect the plugin setup and every problem in it; never raises ``Exception``."""
    issues: list[DiagnosticIssue] = []
    config, definitions = _summarize_config(issues)
    try:
        specs, load_errors = discover_plugins_with_errors()
    except Exception as error:
        specs, load_errors = (), ()
        message = f"qdash.plugins plugins cannot be listed: {error}"
        issues.append(
            DiagnosticIssue("error", "plugin_load_error", message, PLUGIN_ENTRY_POINT_GROUP)
        )
    for failure in load_errors:
        message = f"Plugin {failure.plugin_id!r} cannot be loaded: {failure.error}"
        issues.append(DiagnosticIssue("error", "plugin_load_error", message, failure.origin))
    _check_consistency(issues, config, definitions, specs)
    if check_modules:
        _check_modules(issues, _module_refs(specs, definitions))
    return PluginDiagnosticsReport(
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        config=config,
        plugins=tuple(_summarize_plugin(spec) for spec in specs),
        issues=tuple(issues),
    )


def _names(values: tuple[str, ...]) -> str:
    return ", ".join(values) if values else "-"


def format_plugin_list(report: PluginDiagnosticsReport) -> str:
    """Render the plugin setup of ``report`` for a terminal."""
    config = report.config
    lines = [f"Plugin SDK API: {report.sdk_api_version}", "", "plugins.yaml:"]
    if config.load_error is not None:
        lines.append(f"  cannot be loaded: {config.load_error}")
    else:
        lines.append(f"  default backend: {config.default_backend or '-'}")
        lines.append(f"  backends: {_names(config.configured_backends)}")
    lines += ["", f"{PLUGIN_ENTRY_POINT_GROUP} plugins:"]
    if not report.plugins:
        lines.append("  (none)")
    for plugin in report.plugins:
        lines.append(
            f"  {plugin.id} {plugin.version} ({plugin.name}), SDK API {plugin.sdk_api_version}"
        )
        lines.append(f"    origin: {plugin.origin}")
        lines.append(f"    backends: {_names(plugin.backends)}")
        lines.append(f"    tasks for: {_names(plugin.tasks)}")
        lines.append(f"    schedulers: {_names(plugin.schedulers)}")
        lines.append(f"    hooks: {_names(plugin.hooks)}")
    return "\n".join(lines) + "\n"


def format_plugin_doctor(report: PluginDiagnosticsReport) -> str:
    """Render the issues of ``report``, then a one-line verdict, for a terminal."""
    errors = [issue for issue in report.issues if issue.severity == "error"]
    warnings = [issue for issue in report.issues if issue.severity == "warning"]
    lines = [
        f"Plugin SDK API {report.sdk_api_version}: {len(report.plugins)} qdash.plugins plugin(s)"
    ]
    lines.extend(
        f"{issue.severity.upper()} [{issue.code}] {issue.message}" for issue in [*errors, *warnings]
    )
    verdict = "OK" if report.ok else "FAILED"
    lines.append(f"{verdict}: {len(errors)} error(s), {len(warnings)} warning(s)")
    return "\n".join(lines) + "\n"
