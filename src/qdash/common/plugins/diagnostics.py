"""Inspect the installed plugins and report what would fail when QDash loads them.

:func:`collect_plugin_diagnostics` gathers, without running any plugin's backend, task, or
hook code:

- the plugin contract version this QDash provides;
- ``config/app/plugins.yaml``: the default backend, the configured backends, and the Prefect
  work pool each of them runs on;
- every ``qdash.plugins`` plugin, disabled ones included and marked, loading each spec on its
  own so one broken plugin does not hide the others, and the topology templates each enabled
  plugin's backend manifests ship. Only a manifest's topologies directory resolver runs, and
  the files in that directory are listed, not parsed.

It then reports the problems the subsystem registries would raise at run time for the enabled
plugins, such as two plugins claiming one backend, and, with ``check_modules=True``, every
module path an enabled plugin or ``plugins.yaml`` names that cannot be found. Module paths are
resolved the way the task catalog resolves them: only the top-level package goes through
``importlib.util.find_spec``, and the rest of the dotted name is looked up on the file
system, so no plugin module is executed. Errors are described with
:func:`~qdash.common.plugins.errors.describe_error`, so a report, which the ``/plugins`` API
also returns, quotes no value an exception carried.

``python -m qdash.common.plugins`` prints the report; see ``__main__.py``. This module is
imported by the API and the worker, so it depends on nothing but the plugin SDK, the plugin
registry, and the deployment configuration.
"""

from __future__ import annotations

import dataclasses
import importlib.machinery
import importlib.util
import keyword
import re
import zipfile
import zipimport
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.common.config.plugins import (
    BackendDefinition,
    PluginsConfig,
    get_backend_work_pool,
    get_default_backend,
    load_plugins_config,
)
from qdash.common.config.topology import TOPOLOGY_SUFFIXES
from qdash.common.plugins.errors import describe_error
from qdash.common.plugins.registry import (
    PLUGIN_ENTRY_POINT_GROUP,
    RESERVED_PLUGIN_IDS,
    DisabledPluginClaim,
    PluginLoadError,
    discover_disabled_plugins,
    discover_plugins_with_errors,
    plugin_source,
)
from qdash.common.work_pools import DEFAULT_WORK_POOL
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginCompatibilityError,
    PluginSpec,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    check_sdk_api_compatibility,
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
"""Source, bytecode, and extension suffixes of a module or a package's ``__init__``."""

_ZIP_SUFFIXES: Final = (".py", ".pyc")
"""Suffixes ``zipimport`` loads; it cannot load extension modules."""

_FILE_LOADERS: Final = (
    importlib.machinery.SourceFileLoader,
    importlib.machinery.SourcelessFileLoader,
    importlib.machinery.ExtensionFileLoader,
    importlib.machinery.NamespaceLoader,
)

_BACKEND_NAME_PATTERN: Final = re.compile(r"[a-z][a-z0-9_]*")
"""The backend names the worker's registry (``qdash.workflow.backends.registry``) accepts."""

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
    """A ``qdash.plugins`` plugin that loaded, with the names it contributes.

    ``enabled`` is false when ``plugins.yaml`` disables the plugin, so QDash ignores it.
    """

    id: str
    name: str
    version: str
    sdk_api_version: str
    origin: str
    enabled: bool = True
    backends: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    schedulers: tuple[str, ...] = ()
    hooks: tuple[str, ...] = ()
    before_hooks: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()
    agent_tools: tuple[str, ...] = ()
    exporters: tuple[str, ...] = ()
    knowledge: tuple[str, ...] = ()
    topologies: tuple[str, ...] = ()
    """Topology IDs the backend manifests of an enabled plugin ship; empty when disabled."""

    def to_dict(self) -> dict[str, Any]:
        """Return the summary as JSON-serializable data."""
        return _as_dict(self)


@dataclass(frozen=True)
class PluginsConfigSummary:
    """What ``config/app/plugins.yaml`` configures, or why it could not be read.

    ``backend_work_pools`` maps each configured backend to the Prefect work pool that runs it;
    a backend without ``work_pool`` runs on ``default_work_pool``.
    """

    default_backend: str = ""
    configured_backends: tuple[str, ...] = ()
    backend_work_pools: dict[str, str] = dataclasses.field(default_factory=dict)
    default_work_pool: str = DEFAULT_WORK_POOL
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
) -> tuple[PluginsConfigSummary, PluginsConfig | None]:
    """Return the ``plugins.yaml`` summary and the configuration (``None`` on failure)."""
    try:
        config = load_plugins_config()
        default_backend = get_default_backend()
        work_pools = {name: get_backend_work_pool(name) for name in config.backends}
    except Exception as error:
        problem = describe_error(error)
        message = f"config/app/plugins.yaml cannot be loaded: {problem}"
        issues.append(DiagnosticIssue("error", "plugins_config_error", message, "plugins.yaml"))
        return PluginsConfigSummary(load_error=problem), None
    summary = PluginsConfigSummary(
        default_backend=default_backend,
        configured_backends=tuple(config.backends),
        backend_work_pools=work_pools,
    )
    return summary, config


def _summarize_plugin(
    spec: PluginSpec, *, enabled: bool, topologies: tuple[str, ...] = ()
) -> PluginSummary:
    return PluginSummary(
        id=spec.id,
        name=spec.name,
        version=spec.version,
        sdk_api_version=spec.sdk_api_version,
        origin=plugin_source(spec.id),
        enabled=enabled,
        backends=tuple(backend.name for backend in spec.backends),
        tasks=tuple(tasks.backend for tasks in spec.tasks),
        schedulers=tuple(scheduler.name for scheduler in spec.schedulers),
        hooks=tuple(hook.name for hook in spec.hooks),
        before_hooks=tuple(hook.name for hook in spec.before_hooks),
        routes=tuple(route.name for route in spec.routes),
        agent_tools=tuple(tool.name for tool in spec.agent_tools),
        exporters=tuple(exporter.name for exporter in spec.exporters),
        knowledge=tuple(knowledge.name for knowledge in spec.knowledge),
        topologies=topologies,
    )


def _topology_ids(directory: Path) -> tuple[set[str], int]:
    """Return the topology IDs in ``directory`` and how many files resolve outside it.

    A file counts when it resolves, links followed, to a regular file inside the directory,
    as the topology loader requires; a dangling link or link loop is left out.

    Raises:
        OSError: The directory cannot be resolved or listed.
        RuntimeError: Resolving the directory hit a symlink loop.
    """
    root = directory.resolve(strict=True)
    ids: set[str] = set()
    outside = 0
    for path in directory.iterdir():
        if path.suffix not in TOPOLOGY_SUFFIXES:
            continue
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not resolved.is_relative_to(root):
            outside += 1
        elif resolved.is_file():
            ids.add(path.stem)
    return ids, outside


def _plugin_topologies(spec: PluginSpec, issues: list[DiagnosticIssue]) -> tuple[str, ...]:
    """Return the sorted topology IDs ``spec``'s backend manifests ship.

    A resolver that fails, a directory that cannot be read, and a file that escapes its
    directory are reported as warnings, which the topology loader would log and skip.
    """
    ids: set[str] = set()
    for backend in spec.backends:
        manifest = backend.manifest
        if manifest is None:
            continue
        source = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r} backend {backend.name!r}"
        try:
            directory = manifest.resolve_topologies_dir()
            if directory is None:
                continue
            found, outside = _topology_ids(directory)
        except Exception as error:
            message = f"{source} topologies directory cannot be read: {describe_error(error)}"
            issues.append(DiagnosticIssue("warning", "topologies_dir_error", message, source))
            continue
        ids |= found
        if outside:
            message = (
                f"{source} topologies directory has {outside} file(s) that resolve outside it; "
                "they are skipped"
            )
            issues.append(DiagnosticIssue("warning", "topology_outside_dir", message, source))
    return tuple(sorted(ids))


def _summarize_disabled_claim(claim: DisabledPluginClaim) -> PluginSummary:
    """Describe a disabled entry point from its metadata; its SDK version is unknown."""
    return PluginSummary(
        id=claim.plugin_id,
        name=claim.name,
        version=claim.version,
        sdk_api_version="",
        origin=claim.origin,
        enabled=False,
    )


def _discover(
    plugins_config: PluginsConfig | None, issues: list[DiagnosticIssue]
) -> tuple[
    tuple[PluginSpec, ...],
    tuple[PluginSpec, ...],
    tuple[DisabledPluginClaim, ...],
    tuple[PluginLoadError, ...],
]:
    """Return the enabled specs, disabled specs, disabled entry points, and load errors.

    A disabled entry point is never loaded. Without a readable ``plugins.yaml`` every plugin
    counts as enabled, as the registry would treat it.
    """
    try:
        if plugins_config is None:
            specs, errors = discover_plugins_with_errors(include_disabled=True)
            return specs, (), (), errors
        specs, errors = discover_plugins_with_errors()
    except Exception as error:
        message = f"qdash.plugins plugins cannot be listed: {describe_error(error)}"
        issues.append(
            DiagnosticIssue("error", "plugin_load_error", message, PLUGIN_ENTRY_POINT_GROUP)
        )
        return (), (), (), ()
    # A failure to list the disabled plugins must not hide the enabled ones already found.
    try:
        disabled_specs, disabled_claims = discover_disabled_plugins()
    except Exception as error:
        message = f"Disabled qdash.plugins plugins cannot be listed: {describe_error(error)}"
        issues.append(
            DiagnosticIssue("error", "plugin_load_error", message, PLUGIN_ENTRY_POINT_GROUP)
        )
        return specs, (), (), errors
    return specs, disabled_specs, disabled_claims, errors


def _check_plugin_entries(
    issues: list[DiagnosticIssue], config: PluginsConfig, known_ids: set[str]
) -> None:
    """Warn about each ``plugins.yaml`` plugin entry no installed plugin claims."""
    for plugin_id in sorted(config.plugins.keys() - known_ids):
        message = (
            f"config/app/plugins.yaml configures plugin {plugin_id!r}, but no qdash.plugins "
            "plugin has that id"
        )
        issues.append(DiagnosticIssue("warning", "plugin_config_unknown", message, "plugins.yaml"))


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
    backends: defaultdict[str, list[str]] = defaultdict(list)
    manifests: defaultdict[str, list[str]] = defaultdict(list)
    schedulers: defaultdict[str, list[str]] = defaultdict(list)
    for spec in specs:
        origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
        if spec.id in RESERVED_PLUGIN_IDS:
            message = (
                f"Plugin id {spec.id!r} is reserved for core API routes under /plugins; "
                "rename the plugin. Its routes are not mounted"
            )
            issues.append(DiagnosticIssue("error", "reserved_plugin_id", message, origin))
        for backend in spec.backends:
            backends[backend.name].append(origin)
            if backend.manifest is not None:
                manifests[backend.name].append(origin)
        for scheduler in spec.schedulers:
            schedulers[scheduler.name].append(origin)
    for name in _BUILTIN_SCHEDULERS & schedulers.keys():
        schedulers[name].insert(0, "built-in scheduler")
    if (
        config.load_error is None
        and config.default_backend
        and config.default_backend not in config.configured_backends
        and config.default_backend not in backends
    ):
        message = (
            f"Default backend {config.default_backend!r} is not configured under backends in "
            "config/app/plugins.yaml, and no qdash.plugins plugin provides it"
        )
        issues.append(
            DiagnosticIssue("warning", "default_backend_unconfigured", message, "plugins.yaml")
        )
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

    for name, definition in definitions.items():
        if definition.adapter is not None and _BACKEND_NAME_PATTERN.fullmatch(name) is None:
            message = (
                f"Backend {name!r} in config/app/plugins.yaml has an adapter, but its name is "
                "not a lowercase identifier such as 'my_backend', so the worker rejects it"
            )
            issues.append(DiagnosticIssue("error", "invalid_backend_name", message, "plugins.yaml"))

    if config.load_error is not None:
        # Without plugins.yaml, every task spec would look like it names an unknown backend.
        return
    for spec in specs:
        for tasks in spec.tasks:
            if tasks.backend not in backends and tasks.backend not in definitions:
                origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
                message = (
                    f"{origin} adds tasks to backend {tasks.backend!r}, which no qdash.plugins "
                    "plugin provides and config/app/plugins.yaml does not configure"
                )
                issues.append(DiagnosticIssue("warning", "task_backend_missing", message, origin))
        for knowledge in spec.knowledge:
            backend = knowledge.backend
            if backend is not None and backend not in backends and backend not in definitions:
                origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
                message = (
                    f"{origin} knowledge {knowledge.name!r} describes backend {backend!r}, which "
                    "no qdash.plugins plugin provides and config/app/plugins.yaml does not "
                    "configure"
                )
                issues.append(
                    DiagnosticIssue("warning", "knowledge_backend_missing", message, origin)
                )


def _check_manifest_versions(issues: list[DiagnosticIssue], specs: tuple[PluginSpec, ...]) -> None:
    """Report each manifest whose own ``sdk_api_version`` this QDash cannot honor.

    A plugin spec can be compatible while a manifest it publishes pins a newer contract;
    the API then refuses that manifest, so ``doctor`` reports it and checks the rest.
    """
    for spec in specs:
        origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
        for backend in spec.backends:
            manifest = backend.manifest
            if manifest is None:
                continue
            try:
                check_sdk_api_compatibility(
                    manifest.sdk_api_version, plugin_name=f"{backend.name} ({origin})"
                )
            except PluginCompatibilityError as error:
                source = f"{origin} backend {backend.name!r} manifest"
                issues.append(DiagnosticIssue("error", "incompatible_manifest", str(error), source))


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
            if backend.task_catalog is not None:
                refs.append(_ModuleRef(backend.task_catalog, f"{source} task catalog", "reference"))
        for tasks in spec.tasks:
            source = f"{origin} tasks for backend {tasks.backend!r}"
            refs.extend(_ModuleRef(module, source, "module") for module in tasks.modules)
            if tasks.catalog is not None:
                refs.append(_ModuleRef(tasks.catalog, f"{source} catalog", "reference"))
        refs.extend(
            _ModuleRef(scheduler.target, f"{origin} scheduler {scheduler.name!r}", "reference")
            for scheduler in spec.schedulers
        )
        if spec.config_schema is not None:
            refs.append(_ModuleRef(spec.config_schema, f"{origin} config schema", "reference"))
        refs.extend(
            _ModuleRef(
                knowledge.root,
                f"{origin} knowledge {knowledge.name!r} root",
                "reference" if ":" in knowledge.root else "module",
            )
            for knowledge in spec.knowledge
        )
        for kind, items in (
            ("hook", spec.hooks),
            ("before-hook", spec.before_hooks),
            ("route", spec.routes),
            ("agent tool", spec.agent_tools),
            ("exporter", spec.exporters),
        ):
            refs.extend(
                _ModuleRef(item.target, f"{origin} {kind} {item.name!r}", "reference")
                for item in items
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
    """A search location is served by a custom importer, so nothing is decided."""


_Kind = Literal["package", "module", "namespace", "missing"]


@dataclass(frozen=True)
class _ZipIndex:
    """The entries of one zip archive, read once per diagnostics run."""

    files: frozenset[str]
    directories: frozenset[str]


class _ModuleResolver:
    """Find module paths without importing them, caching each zip archive's listing."""

    def __init__(self) -> None:
        self._zip_indexes: dict[Path, _ZipIndex | None] = {}

    def is_resolvable(self, module: str) -> bool:
        """Whether ``module`` can be found, importing at most its top-level package's finder.

        Submodules are looked up in the package's directories and zip archives. A package a
        custom, non-file-system importer serves is assumed to hold its submodules.

        Raises:
            Exception: ``importlib.util.find_spec`` failed in an unexpected way.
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
        on_file_system = isinstance(spec.loader, (*_FILE_LOADERS, zipimport.zipimporter))
        locations = [str(location) for location in spec.submodule_search_locations]
        try:
            for depth, part in enumerate(rest):
                child = self._child(locations, part, on_file_system=on_file_system)
                if child is False:
                    return False
                if child is True:
                    return depth == len(rest) - 1
                locations = child
        except (_Unknown, OSError, zipfile.BadZipFile):
            return True
        return True

    def _child(self, locations: list[str], part: str, *, on_file_system: bool) -> list[str] | bool:
        """Resolve submodule ``part`` across a package's locations, as the path finder does.

        Returns the search locations of a package, ``True`` for a plain module, and ``False``
        when no location holds ``part``.

        Raises:
            _Unknown: A location is neither a directory nor inside a zip archive, and the
                package is not served from the file system.
        """
        portions: list[str] = []
        for location in locations:
            base = Path(location)
            if base.is_dir():
                kind = _kind_in_directory(base, part)
            else:
                kind = self._kind_in_zip(location, part, on_file_system=on_file_system)
            child = f"{location}/{part}"
            if kind == "package":
                return [child]
            if kind == "module":
                return True
            if kind == "namespace":
                portions.append(child)
        return portions or False

    def _kind_in_zip(self, location: str, part: str, *, on_file_system: bool) -> _Kind:
        found = self._zip_index(location)
        if found is None:
            # A file-system location that does not exist holds nothing.
            if on_file_system:
                return "missing"
            raise _Unknown(location)
        index, inner = found
        prefix = f"{inner}/{part}" if inner else part
        if any(f"{prefix}/__init__{suffix}" in index.files for suffix in _ZIP_SUFFIXES):
            return "package"
        if any(f"{prefix}{suffix}" in index.files for suffix in _ZIP_SUFFIXES):
            return "module"
        if prefix in index.directories:
            return "namespace"
        return "missing"

    def _zip_index(self, location: str) -> tuple[_ZipIndex, str] | None:
        """Return the listing of the zip archive holding ``location`` and the path inside it."""
        path = Path(location)
        for archive in (path, *path.parents):
            if not archive.is_file():
                continue
            if archive not in self._zip_indexes:
                self._zip_indexes[archive] = _read_zip_index(archive)
            index = self._zip_indexes[archive]
            if index is None:
                return None
            inner = path.relative_to(archive).as_posix()
            return index, "" if inner == "." else inner
        return None


def _read_zip_index(archive: Path) -> _ZipIndex | None:
    if not zipfile.is_zipfile(archive):
        return None
    with zipfile.ZipFile(archive) as opened:
        names = opened.namelist()
    # Only an explicit directory entry makes a namespace portion, as zipimport requires.
    directories = frozenset(name.rstrip("/") for name in names if name.endswith("/"))
    return _ZipIndex(files=frozenset(names), directories=directories)


def _kind_in_directory(base: Path, part: str) -> _Kind:
    directory = base / part
    if any((directory / f"__init__{suffix}").is_file() for suffix in _MODULE_SUFFIXES):
        return "package"
    if any((base / f"{part}{suffix}").is_file() for suffix in _MODULE_SUFFIXES):
        return "module"
    if directory.is_dir():
        return "namespace"
    return "missing"


def _check_modules(issues: list[DiagnosticIssue], refs: list[_ModuleRef]) -> None:
    resolver = _ModuleResolver()
    for ref in refs:
        module = _referenced_module(ref)
        if module is None:
            expected = (
                "'<module.path>:<attribute>'" if ref.kind == "reference" else "a dotted module path"
            )
            message = f"{ref.source} names {ref.value!r}, which is not {expected}"
            issues.append(DiagnosticIssue("error", "invalid_reference", message, ref.source))
            continue
        try:
            resolvable = resolver.is_resolvable(module)
        except Exception as error:
            message = (
                f"Module {module!r} named by {ref.source} cannot be checked: "
                f"{describe_error(error)}"
            )
            issues.append(DiagnosticIssue("error", "module_check_error", message, ref.source))
            continue
        if not resolvable:
            message = f"Module {module!r} named by {ref.source} cannot be found"
            issues.append(DiagnosticIssue("error", "module_not_found", message, ref.source))


def collect_plugin_diagnostics(*, check_modules: bool = False) -> PluginDiagnosticsReport:
    """Collect the plugin setup and every problem in it; never raises ``Exception``."""
    issues: list[DiagnosticIssue] = []
    config, plugins_config = _summarize_config(issues)
    definitions: dict[str, BackendDefinition] = (
        plugins_config.backends if plugins_config is not None else {}
    )
    specs, disabled_specs, disabled_claims, load_errors = _discover(plugins_config, issues)
    for failure in load_errors:
        message = f"Plugin {failure.plugin_id!r} cannot be loaded: {describe_error(failure.error)}"
        issues.append(DiagnosticIssue("error", "plugin_load_error", message, failure.origin))
    if plugins_config is not None:
        known_ids = (
            {spec.id for spec in (*specs, *disabled_specs)}
            | {claim.plugin_id for claim in disabled_claims}
            | {f.plugin_id for f in load_errors}
        )
        _check_plugin_entries(issues, plugins_config, known_ids)
    _check_consistency(issues, config, definitions, specs)
    _check_manifest_versions(issues, specs)
    topologies = {spec.id: _plugin_topologies(spec, issues) for spec in specs}
    if check_modules:
        _check_modules(issues, _module_refs(specs, definitions))
    return PluginDiagnosticsReport(
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        config=config,
        plugins=tuple(
            sorted(
                (
                    *(
                        _summarize_plugin(spec, enabled=True, topologies=topologies[spec.id])
                        for spec in specs
                    ),
                    *(_summarize_plugin(spec, enabled=False) for spec in disabled_specs),
                    *(_summarize_disabled_claim(claim) for claim in disabled_claims),
                ),
                key=lambda plugin: plugin.id,
            )
        ),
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
        pools = tuple(f"{name}={pool}" for name, pool in config.backend_work_pools.items())
        lines.append(f"  work pools: {_names(pools)}")
    lines += ["", f"{PLUGIN_ENTRY_POINT_GROUP} plugins:"]
    failures = [issue for issue in report.issues if issue.code == "plugin_load_error"]
    if not report.plugins and not failures:
        lines.append("  (none)")
    for plugin in report.plugins:
        state = "" if plugin.enabled else " [disabled]"
        lines.append(
            f"  {plugin.id} {plugin.version} ({plugin.name}), SDK API "
            f"{plugin.sdk_api_version}{state}"
        )
        lines.append(f"    origin: {plugin.origin}")
        lines.append(f"    backends: {_names(plugin.backends)}")
        lines.append(f"    tasks for: {_names(plugin.tasks)}")
        lines.append(f"    schedulers: {_names(plugin.schedulers)}")
        lines.append(f"    hooks: {_names(plugin.hooks)}")
        lines.append(f"    before-hooks: {_names(plugin.before_hooks)}")
        lines.append(f"    routes: {_names(plugin.routes)}")
        lines.append(f"    agent tools: {_names(plugin.agent_tools)}")
        lines.append(f"    exporters: {_names(plugin.exporters)}")
        lines.append(f"    knowledge: {_names(plugin.knowledge)}")
        lines.append(f"    topologies: {_names(plugin.topologies)}")
    for failure in failures:
        lines.append(f"  cannot be loaded: {failure.message}")
        lines.append(f"    origin: {failure.source}")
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
