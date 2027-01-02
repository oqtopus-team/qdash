"""Inspect the installed plugins and report what would fail when QDash loads them.

:func:`collect_plugin_diagnostics` gathers, without running any plugin's backend, task, or
hook code:

- the plugin contract version this QDash provides;
- ``config/app/plugins.yaml``: the default backend, the configured backends, and the Prefect
  work pool each of them runs on;
- every ``qdash.plugins`` plugin, disabled ones included and marked, loading each spec on its
  own so one broken plugin does not hide the others, and the topology templates each enabled
  plugin's backend manifests ship. Only a manifest's topologies directory resolver runs, and
  the files in that directory are listed, not parsed. When ``plugins.yaml`` cannot be read, no
  plugin is loaded, since the report could not tell which ones it disables.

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
import os
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from qdash.common.config.plugins import (
    BackendDefinition,
    PluginsConfig,
    get_backend_work_pool,
    get_default_backend,
    load_plugins_config,
)
from qdash.common.config.topology import TOPOLOGY_SUFFIXES
from qdash.common.plugins._module_resolver import _check_modules, _ModuleRef
from qdash.common.plugins._report_format import format_plugin_doctor, format_plugin_list
from qdash.common.plugins.backend_names import is_valid_backend_name
from qdash.common.plugins.errors import PluginImportError, describe_error
from qdash.common.plugins.registry import (
    PLUGIN_ENTRY_POINT_GROUP,
    RESERVED_PLUGIN_IDS,
    DisabledPluginClaim,
    PluginLoadError,
    discover_disabled_plugins,
    discover_plugins_with_errors,
    plugin_distribution_version,
    plugin_source,
)
from qdash.common.scheduling_policies import BUILTIN_SCHEDULING_POLICIES
from qdash.common.work_pools import DEFAULT_WORK_POOL
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    IdentityTargetPlanner,
    PluginCompatibilityError,
    PluginSpec,
)
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility, parse_semver

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

__all__ = [
    "CompatibilityStatus",
    "DiagnosticIssue",
    "PluginDiagnosticsReport",
    "PluginStatus",
    "PluginSummary",
    "PluginsConfigSummary",
    "collect_plugin_diagnostics",
    "format_plugin_doctor",
    "format_plugin_list",
]

_BUILTIN_PLANNERS: Final = frozenset({IdentityTargetPlanner.name})

Severity = Literal["error", "warning"]

PluginStatus = Literal["enabled", "disabled", "incompatible", "unavailable", "failed"]
"""Whether QDash uses a plugin, and if not, why: disabled in ``plugins.yaml``, built for a
contract this QDash cannot honor, missing a module it needs, or failing to load otherwise."""

CompatibilityStatus = Literal["compatible", "incompatible", "unknown"]
"""Whether the plugin's contract version is honored; ``unknown`` when its spec never loaded."""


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
    """A ``qdash.plugins`` plugin, with the names it contributes when its spec loaded.

    ``status`` is the plugin's single state; QDash uses it only when it is ``enabled``.
    ``version`` and ``required_sdk_api_version`` come from the spec, so both are ``None`` when
    the spec did not load; a malformed contract version is never reported.
    ``distribution_version`` is the installed package's version, or ``None`` when unknown.
    ``capabilities`` maps each backend manifest of a loaded plugin to its capability names,
    ``missing_dependencies`` lists the modules it names that cannot be found, and ``warnings``
    repeats the warning issues whose source is the plugin.
    """

    id: str
    name: str
    origin: str
    version: str | None = None
    required_sdk_api_version: str | None = None
    distribution_version: str | None = None
    status: PluginStatus = "enabled"
    compatibility_status: CompatibilityStatus = "compatible"
    backends: tuple[str, ...] = ()
    tasks: tuple[str, ...] = ()
    # The target planners, under the report key the API and the UI read.
    target_planners: tuple[str, ...] = ()
    scheduling_policies: tuple[str, ...] = ()
    hooks: tuple[str, ...] = ()
    before_hooks: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()
    agent_tools: tuple[str, ...] = ()
    exporters: tuple[str, ...] = ()
    knowledge: tuple[str, ...] = ()
    topologies: tuple[str, ...] = ()
    """Topology IDs the backend manifests of a loaded plugin ship; empty when disabled."""
    capabilities: dict[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    missing_dependencies: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        """Whether QDash uses the plugin."""
        return self.status == "enabled"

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
    """Everything :func:`collect_plugin_diagnostics` found.

    ``installed_sdk_api_version`` is the plugin SDK contract version this QDash provides.
    """

    installed_sdk_api_version: str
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
        origin=plugin_source(spec.id),
        version=spec.version,
        required_sdk_api_version=_validated_sdk_api_version(spec.sdk_api_version),
        distribution_version=plugin_distribution_version(spec.id),
        status="enabled" if enabled else "disabled",
        backends=tuple(backend.name for backend in spec.backends),
        tasks=tuple(tasks.backend for tasks in spec.tasks),
        target_planners=tuple(planner.name for planner in spec.target_planners),
        scheduling_policies=tuple(policy.name for policy in spec.scheduling_policies),
        hooks=tuple(hook.name for hook in spec.hooks),
        before_hooks=tuple(hook.name for hook in spec.before_hooks),
        routes=tuple(route.name for route in spec.routes),
        agent_tools=tuple(tool.name for tool in spec.agent_tools),
        exporters=tuple(exporter.name for exporter in spec.exporters),
        knowledge=tuple(knowledge.name for knowledge in spec.knowledge),
        topologies=topologies,
    )


def _capabilities(spec: PluginSpec) -> dict[str, tuple[str, ...]]:
    return {
        backend.name: backend.manifest.capability_names()
        for backend in spec.backends
        if backend.manifest is not None
    }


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
    """Describe a disabled entry point from its metadata; its spec and SDK version are unknown."""
    return PluginSummary(
        id=claim.plugin_id,
        name=claim.name,
        origin=claim.origin,
        distribution_version=claim.distribution_version,
        status="disabled",
        compatibility_status="unknown",
    )


def _validated_sdk_api_version(version: str | None) -> str | None:
    """``version`` when it is ``MAJOR.MINOR.PATCH``, else ``None``.

    A malformed version is an arbitrary string the plugin controls, so it is never reported.
    """
    if version is None:
        return None
    try:
        parse_semver(version)
    except PluginCompatibilityError:
        return None
    return version


def _incompatible_message(failure: PluginLoadError) -> str:
    required = _validated_sdk_api_version(failure.required_sdk_api_version)
    if required is None:
        return (
            f"Plugin {failure.plugin_id!r} declares a malformed qdash-plugin-sdk API version. "
            "Ask its maintainer to declare REQUIRED_SDK_API_VERSION as 'MAJOR.MINOR.PATCH' "
            f"compatible with API {PLUGIN_SDK_API_VERSION}"
        )
    current_major = parse_semver(PLUGIN_SDK_API_VERSION)[0]
    return (
        f"Plugin {failure.plugin_id!r} requires qdash-plugin-sdk API {required}, but this QDash "
        f"provides API {PLUGIN_SDK_API_VERSION}. Install a release of the plugin built for API "
        f"{current_major}.x, or a QDash release that provides API {required}"
    )


def _summarize_load_failure(
    failure: PluginLoadError, issues: list[DiagnosticIssue]
) -> PluginSummary | None:
    """Report ``failure`` and describe its plugin; ``None`` when listing plugins failed."""
    error = failure.error
    missing = error.missing_module if isinstance(error, PluginImportError) else None
    if isinstance(error, PluginCompatibilityError):
        message = _incompatible_message(failure)
        issues.append(DiagnosticIssue("error", "incompatible_plugin", message, failure.origin))
    else:
        message = f"Plugin {failure.plugin_id!r} cannot be loaded: {describe_error(error)}"
        issues.append(DiagnosticIssue("error", "plugin_load_error", message, failure.origin))
    if failure.plugin_id == "*":
        return None
    status: PluginStatus = "failed"
    if isinstance(error, PluginCompatibilityError):
        status = "incompatible"
    elif missing is not None:
        status = "unavailable"
    return PluginSummary(
        id=failure.plugin_id,
        name=failure.plugin_id,
        origin=failure.origin,
        required_sdk_api_version=_validated_sdk_api_version(failure.required_sdk_api_version),
        distribution_version=failure.distribution_version,
        status=status,
        compatibility_status="incompatible" if status == "incompatible" else "unknown",
        missing_dependencies=(missing,) if missing is not None else (),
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

    A disabled entry point is never loaded. Without a readable ``plugins.yaml`` nothing is
    loaded: which plugins it disables is unknown, so loading any could run a plugin the
    operator turned off. The configuration error is the report.
    """
    if plugins_config is None:
        return (), (), (), ()
    try:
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
    *,
    configured_default: str = "",
) -> None:
    """Report clashing names and a default backend nothing provides.

    ``configured_default`` is the ``default_backend`` of ``plugins.yaml``. When it is not
    installed, ``config.default_backend`` holds the backend QDash uses instead, and the
    warning names both.
    """
    backends: defaultdict[str, list[str]] = defaultdict(list)
    manifests: defaultdict[str, list[str]] = defaultdict(list)
    planners: defaultdict[str, list[str]] = defaultdict(list)
    policies: defaultdict[str, list[str]] = defaultdict(list)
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
        for planner in spec.target_planners:
            planners[planner.name].append(origin)
        for policy in spec.scheduling_policies:
            policies[policy.name].append(origin)
    for name in _BUILTIN_PLANNERS & planners.keys():
        planners[name].insert(0, "built-in target planner")
    for name in policies.keys() & set(BUILTIN_SCHEDULING_POLICIES):
        policies[name].insert(0, "built-in scheduling policy")
    requested = configured_default or config.default_backend
    if (
        config.load_error is None
        and requested
        and requested not in config.configured_backends
        and requested not in backends
    ):
        message = (
            f"Default backend {requested!r} is not configured under backends in "
            "config/app/plugins.yaml, and no qdash.plugins plugin provides it"
        )
        if requested != config.default_backend:
            message += f"; QDash uses {config.default_backend!r} instead"
        issues.append(
            DiagnosticIssue("warning", "default_backend_unconfigured", message, "plugins.yaml")
        )
    _report_duplicates(issues, "duplicate_backend", "Backend", backends)
    _report_duplicates(issues, "duplicate_manifest", "Backend manifest", manifests)
    _report_duplicates(issues, "duplicate_target_planner", "Target planner", planners)
    _report_duplicates(issues, "duplicate_scheduling_policy", "Scheduling policy", policies)

    for name, definition in definitions.items():
        if definition.adapter is None and name not in backends:
            if definition.plugin_only and name != requested:
                continue
            message = (
                f"Backend {name!r} is configured in config/app/plugins.yaml without an adapter, "
                "and no qdash.plugins plugin provides it"
            )
            issues.append(
                DiagnosticIssue("warning", "backend_provider_missing", message, "plugins.yaml")
            )

    for name, definition in definitions.items():
        if definition.adapter is not None and not is_valid_backend_name(name):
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


def _disabled_plugin_ids(
    config: PluginsConfig,
    disabled_specs: tuple[PluginSpec, ...],
    disabled_claims: tuple[DisabledPluginClaim, ...],
) -> set[str]:
    """The ids of installed plugins, and of ``plugins.yaml`` entries, that are disabled."""
    return (
        {spec.id for spec in disabled_specs}
        | {claim.plugin_id for claim in disabled_claims}
        | {plugin_id for plugin_id, entry in config.plugins.items() if not entry.enabled}
    )


def _disabled_provider(
    backend: str,
    disabled_specs: tuple[PluginSpec, ...],
    disabled_ids: set[str],
) -> str | None:
    """The id of a disabled plugin that would provide ``backend``, or ``None``.

    A disabled entry point is never loaded, so its backends are unknown; a plugin whose id is
    the backend name, as ``qubex`` provides ``qubex``, counts as its provider.
    """
    for spec in disabled_specs:
        if any(item.name == backend for item in spec.backends):
            return spec.id
    return backend if backend in disabled_ids else None


def _check_disabled_providers(
    issues: list[DiagnosticIssue],
    config: PluginsConfig,
    default_backend: str,
    specs: tuple[PluginSpec, ...],
    disabled_specs: tuple[PluginSpec, ...],
    disabled_claims: tuple[DisabledPluginClaim, ...],
) -> None:
    """Report backends that need a plugin ``plugins.yaml`` disables.

    - The default backend, when no enabled plugin provides it and ``plugins.yaml`` gives it no
      adapter, but a disabled plugin would. An image that leaves the backend's plugin out,
      such as a lightweight API, is not reported: only a plugin turned off is.
    - The lender a backend manifest's ``inherits_tasks_from`` names, when no enabled plugin
      provides it and ``plugins.yaml`` gives it no adapter: the borrowing backend then has
      none of the tasks it inherits.
    """
    provided = {backend.name for spec in specs for backend in spec.backends}
    with_adapter = {name for name, item in config.backends.items() if item.adapter is not None}
    disabled_ids = _disabled_plugin_ids(config, disabled_specs, disabled_claims)

    if default_backend and default_backend not in provided | with_adapter:
        provider = _disabled_provider(default_backend, disabled_specs, disabled_ids)
        if provider is not None:
            message = (
                f"Default backend {default_backend!r} comes from plugin {provider!r}, which "
                f"config/app/plugins.yaml disables, so no calibration can run. Enable plugin "
                f"{provider!r}, or set DEFAULT_BACKEND (or default_backend) to an enabled "
                "backend"
            )
            issues.append(
                DiagnosticIssue(
                    "error", "default_backend_provider_disabled", message, "plugins.yaml"
                )
            )

    for spec in specs:
        for backend in spec.backends:
            manifest = backend.manifest
            if manifest is None or manifest.inherits_tasks_from is None:
                continue
            lender = manifest.inherits_tasks_from
            if lender in provided | with_adapter:
                continue
            origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
            provider = _disabled_provider(lender, disabled_specs, disabled_ids)
            cause = (
                f"plugin {provider!r}, which provides it, is disabled in config/app/plugins.yaml"
                if provider is not None
                else "no enabled qdash.plugins plugin provides it"
            )
            fix = (
                f"enable plugin {provider!r}"
                if provider is not None
                else f"install the plugin that provides {lender!r}"
            )
            message = (
                f"Backend {backend.name!r} inherits its tasks from backend {lender!r}, but "
                f"{cause}, so {backend.name!r} has none of those tasks. Using {backend.name!r} "
                f"needs {lender!r} as well: {fix}"
            )
            issues.append(DiagnosticIssue("error", "task_lender_missing", message, origin))


def _check_manifest_versions(
    issues: list[DiagnosticIssue], specs: tuple[PluginSpec, ...]
) -> set[str]:
    """Report each manifest whose own ``sdk_api_version`` override cannot be honored.

    A manifest without a version is covered by its plugin's ``PluginSpec.sdk_api_version``,
    which the registry checked before loading the plugin. A manifest can still pin a newer
    contract; the API then refuses that manifest, so ``doctor`` reports it and checks the
    rest. Returns the ids of plugins with an incompatible manifest.
    """
    incompatible: set[str] = set()
    for spec in specs:
        origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r}"
        for backend in spec.backends:
            manifest = backend.manifest
            if manifest is None or manifest.sdk_api_version is None:
                continue
            source = f"{origin} backend {backend.name!r} manifest"
            try:
                check_sdk_api_compatibility(
                    manifest.sdk_api_version, plugin_name=f"{backend.name} ({origin})"
                )
            except PluginCompatibilityError as error:
                issues.append(DiagnosticIssue("error", "incompatible_manifest", str(error), source))
                incompatible.add(spec.id)
    return incompatible


def _module_refs(
    specs: tuple[PluginSpec, ...], definitions: Mapping[str, BackendDefinition]
) -> list[_ModuleRef]:
    refs: list[_ModuleRef] = []
    for spec in specs:
        start = len(refs)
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
            _ModuleRef(planner.target, f"{origin} target planner {planner.name!r}", "reference")
            for planner in spec.target_planners
        )
        refs.extend(
            _ModuleRef(policy.target, f"{origin} scheduling policy {policy.name!r}", "reference")
            for policy in spec.scheduling_policies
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
        refs[start:] = [dataclasses.replace(ref, plugin_id=spec.id) for ref in refs[start:]]
    for name, definition in definitions.items():
        source = f"plugins.yaml backend {name!r}"
        if definition.adapter is not None:
            refs.append(_ModuleRef(definition.adapter, f"{source} adapter", "reference"))
        refs.extend(
            _ModuleRef(module, f"{source} task module", "module")
            for module in definition.task_modules
        )
    return refs


def _plugin_warnings(plugin_id: str, issues: list[DiagnosticIssue]) -> tuple[str, ...]:
    """The messages of the warning issues whose source is plugin ``plugin_id`` or a part of it."""
    origin = f"{PLUGIN_ENTRY_POINT_GROUP} plugin {plugin_id!r}"
    return tuple(
        issue.message
        for issue in issues
        if issue.severity == "warning"
        and (issue.source == origin or issue.source.startswith(f"{origin} "))
    )


def _summarize_enabled(
    spec: PluginSpec,
    *,
    topologies: tuple[str, ...],
    incompatible: set[str],
    missing: tuple[str, ...],
    warnings: tuple[str, ...],
) -> PluginSummary:
    status: PluginStatus = "enabled"
    compatibility: CompatibilityStatus = "compatible"
    if spec.id in incompatible:
        status, compatibility = "incompatible", "incompatible"
    elif missing:
        status = "unavailable"
    return dataclasses.replace(
        _summarize_plugin(spec, enabled=True, topologies=topologies),
        status=status,
        compatibility_status=compatibility,
        capabilities=_capabilities(spec),
        missing_dependencies=missing,
        warnings=warnings,
    )


def collect_plugin_diagnostics(*, check_modules: bool = False) -> PluginDiagnosticsReport:
    """Collect the plugin setup and every problem in it; never raises ``Exception``."""
    issues: list[DiagnosticIssue] = []
    config, plugins_config = _summarize_config(issues)
    definitions: dict[str, BackendDefinition] = (
        plugins_config.backends if plugins_config is not None else {}
    )
    specs, disabled_specs, disabled_claims, load_errors = _discover(plugins_config, issues)
    failed = [_summarize_load_failure(failure, issues) for failure in load_errors]
    if plugins_config is not None:
        known_ids = (
            {spec.id for spec in (*specs, *disabled_specs)}
            | {claim.plugin_id for claim in disabled_claims}
            | {f.plugin_id for f in load_errors}
        )
        _check_plugin_entries(issues, plugins_config, known_ids)
    # DEFAULT_BACKEND is used as it is; only the plugins.yaml default can give way.
    configured_default = (
        plugins_config.default_backend
        if plugins_config is not None and not os.environ.get("DEFAULT_BACKEND", "")
        else ""
    )
    _check_consistency(issues, config, definitions, specs, configured_default=configured_default)
    if plugins_config is not None:
        _check_disabled_providers(
            issues, plugins_config, config.default_backend, specs, disabled_specs, disabled_claims
        )
    incompatible = _check_manifest_versions(issues, specs)
    topologies = {spec.id: _plugin_topologies(spec, issues) for spec in specs}
    missing: defaultdict[str, list[str]] = defaultdict(list)
    if check_modules:
        for problem in _check_modules(_module_refs(specs, definitions)):
            issues.append(
                DiagnosticIssue("error", problem.code, problem.message, problem.ref.source)
            )
            if problem.module and problem.ref.plugin_id is not None:
                missing[problem.ref.plugin_id].append(problem.module)
    enabled = (
        _summarize_enabled(
            spec,
            topologies=topologies[spec.id],
            incompatible=incompatible,
            missing=tuple(dict.fromkeys(missing.get(spec.id, ()))),
            warnings=_plugin_warnings(spec.id, issues),
        )
        for spec in specs
    )
    return PluginDiagnosticsReport(
        installed_sdk_api_version=PLUGIN_SDK_API_VERSION,
        config=config,
        plugins=tuple(
            sorted(
                (
                    *enabled,
                    *(_summarize_plugin(spec, enabled=False) for spec in disabled_specs),
                    *(_summarize_disabled_claim(claim) for claim in disabled_claims),
                    *(summary for summary in failed if summary is not None),
                ),
                key=lambda plugin: plugin.id,
            )
        ),
        issues=tuple(issues),
    )
