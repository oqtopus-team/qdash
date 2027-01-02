"""The unified plugin contract: one ``PluginSpec`` per installed plugin.

A plugin publishes a :class:`PluginSpec` through a ``qdash.plugins`` entry point named after
its ``id``, such as ``my-lab = "my_lab.plugin:PLUGIN"``. The specs nest in three levels:

* :class:`PluginSpec` is the unit of registration: one per plugin, with its identity, its
  SDK contract version, and every contribution below. ``plugins.yaml`` enables, disables
  and configures it as a whole.
* :class:`BackendSpec` registers one backend: its name, the ``BaseBackend`` adapter the
  worker builds, its task modules, and its :class:`~qdash.plugin_sdk.BackendManifest`.
* :class:`~qdash.plugin_sdk.BackendManifest` is the backend's static, API-side metadata
  (its label, bundled task catalog, flow templates, chip topologies, and API-side
  capabilities such as chip setup) that the API reads without importing the adapter or
  any hardware library.

The other contributions are task modules for another plugin's backend (:class:`TaskSpec`),
target planners (:class:`TargetPlannerSpec`), scheduling policies
(:class:`SchedulingPolicySpec`), after-hooks (:class:`HookSpec`), before-hooks
(:class:`BeforeHookSpec`), API routes (:class:`ApiRouteSpec`), agent tools
(:class:`AgentToolSpec`), event exporters (:class:`ExporterSpec`), and task knowledge
(:class:`KnowledgeSpec`). Their targets are ``"<module>:<attribute>"`` strings (or, for
knowledge, a package path) that QDash imports only when it uses them, so loading a spec
imports nothing but the module that defines it.

Every value is checked when it is constructed, so a malformed spec fails where the plugin
defines it rather than when QDash first uses one of its specs.
"""

from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from qdash.plugin_sdk._freeze import freeze
from qdash.plugin_sdk.compatibility import parse_semver
from qdash.plugin_sdk.manifest import BackendManifest

__all__ = [
    "AgentToolSpec",
    "ApiRouteSpec",
    "BackendSpec",
    "BeforeHookSpec",
    "ExporterSpec",
    "HookSpec",
    "KnowledgeSpec",
    "PluginSpec",
    "SchedulingPolicySpec",
    "TargetPlannerSpec",
    "TaskSpec",
]

_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")
_SLUG_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")
_ROUTE_PREFIX_PATTERN: Final = re.compile(r"^(?:/[A-Za-z0-9._~-]+)+$")


def _is_dotted_identifier(path: str) -> bool:
    return all(part.isidentifier() and not keyword.iskeyword(part) for part in path.split("."))


def _is_package_path(value: object) -> bool:
    return isinstance(value, str) and _is_dotted_identifier(value)


def _check_pattern(kind: str, value: object, pattern: re.Pattern[str], example: str) -> None:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        msg = f"Invalid {kind} {value!r}: expected a lowercase name such as {example!r}"
        raise ValueError(msg)


def _check_reference(owner: str, value: object) -> None:
    """Reject ``value`` unless it is a ``"<module.path>:<attribute.path>"`` reference."""
    if isinstance(value, str):
        module, sep, attribute = value.partition(":")
        if sep and _is_dotted_identifier(module) and _is_dotted_identifier(attribute):
            return
    msg = (
        f"{owner} reference {value!r} is malformed: expected '<module.path>:<AttributeName>', "
        "such as 'my_lab.backend:MyBackend'"
    )
    raise ValueError(msg)


def _check_events(owner: str, events: object) -> None:
    """Reject ``events`` unless it is a tuple of non-empty event names."""
    if not isinstance(events, tuple):
        msg = f"{owner} events must be a tuple of event names"
        raise TypeError(msg)
    for event in events:
        if not isinstance(event, str) or not event.strip():
            msg = f"{owner} event {event!r} must be a non-empty string"
            raise ValueError(msg)


def _check_unique(plugin_id: str, kind: str, names: list[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            msg = f"Plugin {plugin_id!r} contributes {kind} {name!r} more than once"
            raise ValueError(msg)
        seen.add(name)


@dataclass(frozen=True)
class BackendSpec:
    """A backend a plugin adds: how QDash builds it, and what describes it.

    The worker imports :attr:`adapter` only when it runs the backend; the API reads
    :attr:`manifest` and :attr:`task_catalog` without importing it, so a backend whose
    hardware library is missing still shows up, with its tasks, in the API.

    Attributes:
        name: Backend name, a lowercase identifier such as ``"my_lab"``.
        adapter: ``"<module>:<attribute>"`` of a ``BaseBackend`` subclass or a factory that
            returns one, imported only when the worker builds the backend. It is called with
            the session config, plus ``mux_mapping=`` and ``plugin_config=`` (the plugin's
            validated ``plugins.yaml`` config) when it declares those keyword parameters.
        manifest: The backend's API-side behavior. ``None`` makes the backend database-only.
        task_modules: Dotted paths of the modules that define the backend's calibration
            tasks, loaded as the backend's own tasks. A package may enumerate its tasks in
            ``ALL_TASKS``; otherwise the tasks its attributes hold count.
        task_catalog: ``"<module>:<attribute>"`` of the catalog that describes the tasks of
            ``task_modules`` to the QDash task catalog in place of parsing their sources, for
            tasks built from functions or generated at run time. The attribute is the path of
            a ``task_catalog.json`` file (relative to the module's directory), a catalog
            document, a sequence of ``TaskCatalogEntry`` records or task classes, or a
            callable without arguments returning one of those. The API imports it only when
            it lists the backend's tasks, and lists them even without a ``manifest``.
    """

    name: str
    adapter: str
    manifest: BackendManifest | None = None
    task_modules: tuple[str, ...] = ()
    task_catalog: str | None = None

    def __post_init__(self) -> None:
        """Reject a malformed name, adapter, manifest, or task module.

        Raises:
            ValueError: A value is malformed, or the manifest names another backend.
            PluginCompatibilityError: The manifest's ``sdk_api_version`` is not
                ``MAJOR.MINOR.PATCH``.
        """
        _check_pattern("backend name", self.name, _BACKEND_NAME_PATTERN, "my_lab")
        _check_reference(f"Backend {self.name!r} adapter", self.adapter)
        if self.manifest is not None:
            if not isinstance(self.manifest, BackendManifest):
                msg = (
                    f"Backend {self.name!r} manifest is {type(self.manifest).__name__}, "
                    "not a BackendManifest"
                )
                raise TypeError(msg)
            if self.manifest.name != self.name:
                msg = (
                    f"Backend {self.name!r} carries the manifest of backend {self.manifest.name!r}"
                )
                raise ValueError(msg)
            if self.manifest.sdk_api_version is not None:
                parse_semver(self.manifest.sdk_api_version)
        if not isinstance(self.task_modules, tuple):
            msg = f"Backend {self.name!r} task_modules must be a tuple of module paths"
            raise TypeError(msg)
        for module in self.task_modules:
            if not isinstance(module, str) or not _is_dotted_identifier(module):
                msg = (
                    f"Backend {self.name!r} task module {module!r} is malformed: expected a "
                    "dotted Python module path, such as 'my_lab.tasks'"
                )
                raise ValueError(msg)
        if self.task_catalog is not None:
            _check_reference(f"Backend {self.name!r} task catalog", self.task_catalog)


@dataclass(frozen=True)
class TargetPlannerSpec:
    """A target planner a plugin adds.

    A calibration step that names the planner (its ``target_planner``) asks it which targets to
    run; see :class:`~qdash.plugin_sdk.TargetPlanner`. A backend's
    ``BackendManifest.default_target_planners`` names the planners of steps that name none.

    Attributes:
        name: Planner name, such as ``"my-lab-cr"``, unique among the installed planners.
        target: ``"<module>:<attribute>"`` of a ``TargetPlanner`` instance, or of a class or
            factory that builds one. The planner's own ``name`` must equal this ``name``. A class or factory that takes a ``config`` parameter
            receives the plugin's validated ``plugins.yaml`` config; otherwise it is called
            without arguments.
    """

    name: str
    target: str

    def __post_init__(self) -> None:
        """Reject a malformed name or target.

        Raises:
            ValueError: The name or target is malformed.
        """
        _check_pattern("target planner name", self.name, _SLUG_PATTERN, "my-lab-cr")
        _check_reference(f"Target planner {self.name!r} target", self.target)


@dataclass(frozen=True)
class SchedulingPolicySpec:
    """A scheduling policy a plugin adds.

    A calibration step that names the policy (its ``scheduling_policy``) asks it in what order
    to start the step's work; see :class:`~qdash.plugin_sdk.SchedulingPolicy`.

    Attributes:
        name: Policy name, such as ``"my-lab-order"``, unique among the installed policies.
        target: ``"<module>:<attribute>"`` of a ``SchedulingPolicy`` instance, or of a class or
            factory that builds one. A class or factory that takes a ``config`` parameter
            receives the plugin's validated ``plugins.yaml`` config; otherwise it is called
            without arguments.
    """

    name: str
    target: str

    def __post_init__(self) -> None:
        """Reject a malformed name or target.

        Raises:
            ValueError: The name or target is malformed.
        """
        _check_pattern("scheduling policy name", self.name, _SLUG_PATTERN, "my-lab-order")
        _check_reference(f"Scheduling policy {self.name!r} target", self.target)


@dataclass(frozen=True)
class TaskSpec:
    """Calibration task modules a plugin adds to a backend another plugin or QDash provides.

    QDash imports the modules when it loads the tasks of ``backend``, after the backend's own
    task modules; a module that is also one of the backend's own, or that an earlier plugin
    adds, is loaded only once, at its first position. A spec with a ``catalog`` is loaded as a
    whole when any of its modules is new, so the tasks QDash runs are the ones it lists. A plugin adds tasks to a backend it contributes itself with
    ``BackendSpec.task_modules`` instead.

    Attributes:
        backend: Name of the backend the tasks run on, such as ``"qubex"``.
        modules: Dotted paths of the modules that define the tasks, such as
            ``("my_lab_tasks.qubex",)``.
        catalog: ``"<module>:<attribute>"`` of the catalog that describes the tasks of
            ``modules`` to the QDash task catalog in place of parsing their sources; it
            takes the forms ``BackendSpec.task_catalog`` takes.
    """

    backend: str
    modules: tuple[str, ...]
    catalog: str | None = None

    def __post_init__(self) -> None:
        """Reject a malformed backend name or module list.

        Raises:
            ValueError: The backend name or a module path is malformed, the list is empty,
                or it names a module twice.
            TypeError: ``modules`` is not a tuple.
        """
        _check_pattern("task backend name", self.backend, _BACKEND_NAME_PATTERN, "qubex")
        if not isinstance(self.modules, tuple):
            msg = f"Tasks for backend {self.backend!r} modules must be a tuple of module paths"
            raise TypeError(msg)
        if not self.modules:
            msg = f"Tasks for backend {self.backend!r} must name at least one module"
            raise ValueError(msg)
        for module in self.modules:
            if not isinstance(module, str) or not _is_dotted_identifier(module):
                msg = (
                    f"Tasks for backend {self.backend!r} module {module!r} is malformed: "
                    "expected a dotted Python module path, such as 'my_lab_tasks.qubex'"
                )
                raise ValueError(msg)
        if len(set(self.modules)) != len(self.modules):
            msg = f"Tasks for backend {self.backend!r} name a module more than once"
            raise ValueError(msg)
        if self.catalog is not None:
            _check_reference(f"Tasks for backend {self.backend!r} catalog", self.catalog)


@dataclass(frozen=True)
class HookSpec:
    """An after-hook a plugin adds.

    Attributes:
        name: Hook name, unique within the plugin, such as ``"notify-slack"``.
        target: ``"<module>:<attribute>"`` of the hook callable, listener object, or listener
            class. A class is built once; when its constructor takes a ``config``
            parameter, it receives the plugin's ``plugins.yaml`` configuration.
        events: Names of the events the hook receives; empty receives every event.
    """

    name: str
    target: str
    events: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject a malformed name, target, or event list.

        Raises:
            ValueError: A value is malformed.
            TypeError: ``events`` is not a tuple.
        """
        _check_pattern("hook name", self.name, _SLUG_PATTERN, "notify-slack")
        _check_reference(f"Hook {self.name!r} target", self.target)
        _check_events(f"Hook {self.name!r}", self.events)


@dataclass(frozen=True)
class BeforeHookSpec:
    """A before-hook a plugin adds; it may stop an execution or task before it starts.

    Attributes:
        name: Hook name, unique among the plugin's before-hooks, such as ``"gate-runs"``.
        target: ``"<module>:<attribute>"`` of a callable taking a ``BeforeEvent`` and
            returning an ``InterceptDecision`` or ``None``, of an object with an
            ``on_before(event)`` method, or of a class building one (see ``HookSpec``).
        events: Names of the before-events the hook receives, such as
            ``"execution.before_start"``; empty receives every before-event.
        fail_closed: Stop the action when the hook cannot decide: its target fails to
            import or build, its config does not validate, it raises, or it returns
            something other than an ``InterceptDecision`` or ``None``. The default,
            ``False``, lets the action go ahead in those cases (fail-open). Set it for a
            safety gate, such as an interlock, whose silence must not mean "allowed".
    """

    name: str
    target: str
    events: tuple[str, ...] = ()
    fail_closed: bool = False

    def __post_init__(self) -> None:
        """Reject a malformed name, target, event list, or ``fail_closed`` flag.

        Raises:
            ValueError: A value is malformed.
            TypeError: ``events`` is not a tuple or ``fail_closed`` is not a bool.
        """
        _check_pattern("before-hook name", self.name, _SLUG_PATTERN, "gate-runs")
        _check_reference(f"Before-hook {self.name!r} target", self.target)
        _check_events(f"Before-hook {self.name!r}", self.events)
        if not isinstance(self.fail_closed, bool):
            msg = f"Before-hook {self.name!r} fail_closed must be a bool"
            raise TypeError(msg)


@dataclass(frozen=True)
class ApiRouteSpec:
    """API routes a plugin adds, mounted under ``/api/plugins/<plugin id><prefix>``.

    The routes require an authenticated user and are left out of the OpenAPI document, so
    the generated clients do not depend on the installed plugins.

    Attributes:
        name: Route group name, unique within the plugin, such as ``"reports"``.
        target: ``"<module>:<attribute>"`` of a FastAPI ``APIRouter`` or a callable that
            returns one without arguments.
        prefix: Path under the plugin's mount point, such as ``"/reports"``; empty mounts
            the router at the plugin's mount point.
    """

    name: str
    target: str
    prefix: str = ""

    def __post_init__(self) -> None:
        """Reject a malformed name, target, or prefix.

        Raises:
            ValueError: A value is malformed.
        """
        _check_pattern("route name", self.name, _SLUG_PATTERN, "reports")
        _check_reference(f"Route {self.name!r} target", self.target)
        if not isinstance(self.prefix, str) or (
            self.prefix and _ROUTE_PREFIX_PATTERN.fullmatch(self.prefix) is None
        ):
            msg = (
                f"Route {self.name!r} prefix {self.prefix!r} must be empty or a path such as "
                "'/reports', without a trailing slash"
            )
            raise ValueError(msg)


@dataclass(frozen=True)
class AgentToolSpec:
    """A tool a plugin offers to the QDash agent.

    QDash lists the tool at ``GET /plugins/agent-tools`` and runs it at
    ``POST /plugins/agent-tools/{plugin_id}/{name}/invoke``; see
    :mod:`qdash.plugin_sdk.agent_tools` for the target contract.

    Attributes:
        name: Tool name, unique within the plugin, such as ``"lookup-fridge"``.
        target: ``"<module>:<attribute>"`` of the tool: a callable taking
            ``(arguments, context)`` or ``(arguments)``, an object with a
            ``run(arguments, context)`` method, or a class building one (see ``HookSpec``).
        description: Sentence telling the agent what the tool does.
        read_only: Whether the tool only reads. A tool that changes state sets ``False``,
            so the agent can ask the user before invoking it.
        input_schema: JSON Schema object describing the tool's ``arguments``. ``None`` uses
            the target's own ``input_schema``, or accepts any object. Stored as a deep,
            read-only copy (mappings as ``MappingProxyType``, lists as tuples), so neither the
            caller's object nor the stored one can change a registered spec, and left out of
            the spec's hash.
    """

    name: str
    target: str
    description: str = ""
    read_only: bool = True
    input_schema: Mapping[str, Any] | None = field(default=None, hash=False)

    def __post_init__(self) -> None:
        """Reject a malformed name, target, description, flag, or input schema.

        Raises:
            ValueError: The name or target is malformed.
            TypeError: ``description``, ``read_only``, or ``input_schema`` has the wrong type.
        """
        _check_pattern("agent tool name", self.name, _SLUG_PATTERN, "lookup-fridge")
        _check_reference(f"Agent tool {self.name!r} target", self.target)
        if not isinstance(self.description, str):
            msg = f"Agent tool {self.name!r} description must be a string"
            raise TypeError(msg)
        if not isinstance(self.read_only, bool):
            msg = f"Agent tool {self.name!r} read_only must be a bool"
            raise TypeError(msg)
        if self.input_schema is not None:
            if not isinstance(self.input_schema, Mapping) or not all(
                isinstance(key, str) for key in self.input_schema
            ):
                msg = f"Agent tool {self.name!r} input_schema must be a mapping with str keys"
                raise TypeError(msg)
            object.__setattr__(self, "input_schema", freeze(self.input_schema))


@dataclass(frozen=True)
class ExporterSpec:
    """An exporter that ships lifecycle events to an external system.

    QDash delivers events to an exporter after the plugins' hooks, with the same fail-open
    rules and target forms as a ``HookSpec``.

    Attributes:
        name: Exporter name, unique within the plugin, such as ``"otel"``.
        target: ``"<module>:<attribute>"`` of the exporter callable, listener, or class.
        events: Names of the events the exporter receives; empty receives every event.
    """

    name: str
    target: str
    events: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject a malformed name, target, or event list.

        Raises:
            ValueError: A value is malformed.
            TypeError: ``events`` is not a tuple.
        """
        _check_pattern("exporter name", self.name, _SLUG_PATTERN, "otel")
        _check_reference(f"Exporter {self.name!r} target", self.target)
        _check_events(f"Exporter {self.name!r}", self.events)


@dataclass(frozen=True)
class KnowledgeSpec:
    """Task knowledge a plugin ships: task backgrounds, labeled examples, and their figures.

    A knowledge plugin can be data only: a package holding a ``task-knowledge.json`` or a
    directory of Markdown task directories, with no hardware dependency. QDash reads it when it
    first looks task knowledge up, never when it loads the spec.

    Attributes:
        name: Knowledge set name, unique within the plugin, such as ``"qubex-tasks"``.
        root: Where the knowledge lives, in one of two forms. A dotted package path, such as
            ``"my_lab_knowledge.data"``, names the package's directory. A
            ``"<module>:<attribute>"`` reference names a ``pathlib.Path`` or ``str``, or a
            callable returning one (or ``None`` for nothing), without arguments. The path is a
            ``task-knowledge.json`` file or a directory: one holding ``task-knowledge.json``,
            or one of ``<category>/<TaskName>/task.md`` (or ``<TaskName>/task.md``) task
            directories with ``examples/*.md`` and their figures.
        backend: Backend the knowledge describes, such as ``"qubex"``, so two backends'
            tasks of one name never collide. ``None`` applies to every backend.
        priority: Layer order: for one task, an entry of a higher priority replaces one of a
            lower priority. Base knowledge keeps ``0``; a site or lab override uses a higher
            value, such as ``100``. Local ``config/task-knowledge`` always wins.
    """

    name: str
    root: str
    backend: str | None = None
    priority: int = 0

    def __post_init__(self) -> None:
        """Reject a malformed name, root, backend, or priority.

        Raises:
            ValueError: The name, root, or backend is malformed.
            TypeError: ``priority`` is not an int.
        """
        _check_pattern("knowledge name", self.name, _SLUG_PATTERN, "qubex-tasks")
        if not _is_package_path(self.root):
            try:
                _check_reference(f"Knowledge {self.name!r} root", self.root)
            except ValueError:
                msg = (
                    f"Knowledge {self.name!r} root {self.root!r} is malformed: expected a "
                    "dotted package path, such as 'my_lab_knowledge.data', or "
                    "'<module.path>:<attribute>', such as 'my_lab_knowledge:KNOWLEDGE_DIR'"
                )
                raise ValueError(msg) from None
        if self.backend is not None:
            _check_pattern("knowledge backend name", self.backend, _BACKEND_NAME_PATTERN, "qubex")
        if not isinstance(self.priority, int) or isinstance(self.priority, bool):
            msg = f"Knowledge {self.name!r} priority must be an int"
            raise TypeError(msg)


@dataclass(frozen=True)
class PluginSpec:
    """What one plugin contributes to QDash: the unit QDash registers, enables and configures.

    A backend plugin lists its backends in :attr:`backends` (each a :class:`BackendSpec`
    carrying its :class:`~qdash.plugin_sdk.BackendManifest`); every other field is an
    optional extension point that defaults to empty.

    Attributes:
        id: Plugin identifier, equal to the name of its ``qdash.plugins`` entry point, such as
            ``"my-lab"``. ``plugins.yaml`` enables, disables, and configures the plugin under
            ``plugins: {<id>: ...}``.
        name: Human-readable plugin name.
        version: The plugin's own release version.
        sdk_api_version: The ``qdash-plugin-sdk`` contract version the plugin was built
            against, as a literal such as ``"1.0.0"``. Required: QDash refuses a plugin whose
            version it cannot honor. A plugin distributed on its own must not assign the
            imported ``PLUGIN_SDK_API_VERSION``, which follows the installed SDK.
        description: One-sentence summary.
        backends: Backends the plugin adds; names must be unique.
        tasks: Task modules the plugin adds to backends it does not contribute itself; at
            most one entry per backend.
        target_planners: Target planners the plugin adds; names must be unique.
        hooks: After-hooks the plugin adds; names must be unique.
        before_hooks: Before-hooks the plugin adds; names must be unique.
        routes: API route groups the plugin adds; names and prefixes must be unique.
        agent_tools: Agent tools the plugin adds; names must be unique.
        exporters: Event exporters the plugin adds; names must be unique.
        knowledge: Task knowledge sets the plugin ships; names must be unique.
        config_schema: ``"<module>:<attribute>"`` of what the plugin's ``plugins.yaml``
            ``config`` mapping is validated into before a hook, exporter, target planner,
            scheduling policy, or agent tool target taking ``config``, or a backend taking
            ``plugin_config``, receives it: a Pydantic model, a dataclass, or a callable taking
            the mapping. ``None`` passes the mapping as a ``dict``.
        scheduling_policies: Scheduling policies the plugin adds; names must be unique.
    """

    id: str
    name: str
    version: str
    sdk_api_version: str
    description: str = ""
    backends: tuple[BackendSpec, ...] = ()
    tasks: tuple[TaskSpec, ...] = ()
    target_planners: tuple[TargetPlannerSpec, ...] = ()
    hooks: tuple[HookSpec, ...] = ()
    before_hooks: tuple[BeforeHookSpec, ...] = ()
    routes: tuple[ApiRouteSpec, ...] = ()
    agent_tools: tuple[AgentToolSpec, ...] = ()
    exporters: tuple[ExporterSpec, ...] = ()
    knowledge: tuple[KnowledgeSpec, ...] = ()
    config_schema: str | None = None
    # Last, so a spec built with positional arguments before it existed binds as it did.
    scheduling_policies: tuple[SchedulingPolicySpec, ...] = ()

    def __post_init__(self) -> None:
        """Reject malformed metadata and duplicate or mistyped specs.

        Raises:
            ValueError: A value is malformed, or two specs of a kind share a name.
            TypeError: A spec list is not a tuple of its spec type.
            PluginCompatibilityError: ``sdk_api_version`` is not ``MAJOR.MINOR.PATCH``.
        """
        _check_pattern("plugin id", self.id, _SLUG_PATTERN, "my-lab")
        for attribute, value in (("name", self.name), ("version", self.version)):
            if not isinstance(value, str) or not value.strip():
                msg = f"Plugin {self.id!r} {attribute} must be a non-empty string"
                raise ValueError(msg)
        if not isinstance(self.description, str):
            msg = f"Plugin {self.id!r} description must be a string"
            raise TypeError(msg)
        parse_semver(self.sdk_api_version)
        if self.config_schema is not None:
            _check_reference(f"Plugin {self.id!r} config schema", self.config_schema)
        spec_lists: tuple[tuple[str, tuple[object, ...], type], ...] = (
            ("backend", self.backends, BackendSpec),
            ("task", self.tasks, TaskSpec),
            ("target planner", self.target_planners, TargetPlannerSpec),
            ("scheduling policy", self.scheduling_policies, SchedulingPolicySpec),
            ("hook", self.hooks, HookSpec),
            ("before-hook", self.before_hooks, BeforeHookSpec),
            ("route", self.routes, ApiRouteSpec),
            ("agent tool", self.agent_tools, AgentToolSpec),
            ("exporter", self.exporters, ExporterSpec),
            ("knowledge set", self.knowledge, KnowledgeSpec),
        )
        for kind, items, item_type in spec_lists:
            if not isinstance(items, tuple) or not all(isinstance(i, item_type) for i in items):
                msg = f"Plugin {self.id!r} {kind}s must be a tuple of {item_type.__name__}"
                raise TypeError(msg)
        _check_unique(self.id, "backend", [backend.name for backend in self.backends])
        _check_unique(self.id, "tasks for backend", [tasks.backend for tasks in self.tasks])
        own = {backend.name for backend in self.backends}
        for tasks in self.tasks:
            if tasks.backend in own:
                msg = (
                    f"Plugin {self.id!r} contributes backend {tasks.backend!r} and tasks for it; "
                    "list the modules in its BackendSpec.task_modules instead"
                )
                raise ValueError(msg)
        _check_unique(self.id, "target planner", [planner.name for planner in self.target_planners])
        _check_unique(
            self.id, "scheduling policy", [policy.name for policy in self.scheduling_policies]
        )
        _check_unique(self.id, "hook", [hook.name for hook in self.hooks])
        _check_unique(self.id, "before-hook", [hook.name for hook in self.before_hooks])
        # Route groups may share a prefix when their paths differ; the API checks the mounted
        # (method, path) pairs for collisions, which a prefix alone cannot reveal.
        _check_unique(self.id, "route", [route.name for route in self.routes])
        _check_unique(self.id, "agent tool", [tool.name for tool in self.agent_tools])
        _check_unique(self.id, "exporter", [exporter.name for exporter in self.exporters])
        _check_unique(self.id, "knowledge set", [knowledge.name for knowledge in self.knowledge])
