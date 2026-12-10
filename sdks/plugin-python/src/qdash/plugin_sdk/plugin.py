"""The unified plugin contract: one ``PluginSpec`` per installed plugin.

A plugin publishes a :class:`PluginSpec` through a ``qdash.plugins`` entry point named after
its ``id``, such as ``my-lab = "my_lab.plugin:PLUGIN"``. The spec lists what the plugin
contributes to QDash: backends with their adapters, manifests and task modules, scheduler
plugins, and hooks. Adapters, schedulers and hooks are ``"<module>:<attribute>"`` strings that
QDash imports only when it uses them, so loading a spec imports nothing but the module that
defines it.

Every value is checked when it is constructed, so a malformed spec fails where the plugin
defines it rather than when QDash first uses one of its contributions.
"""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass
from typing import Final

from qdash.plugin_sdk.compatibility import parse_semver
from qdash.plugin_sdk.manifest import BackendManifest

__all__ = [
    "BackendContribution",
    "HookContribution",
    "PluginSpec",
    "SchedulerContribution",
    "TaskContribution",
]

_BACKEND_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*$")
_SLUG_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")


def _is_dotted_identifier(path: str) -> bool:
    return all(part.isidentifier() and not keyword.iskeyword(part) for part in path.split("."))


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


def _check_unique(plugin_id: str, kind: str, names: list[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            msg = f"Plugin {plugin_id!r} contributes {kind} {name!r} more than once"
            raise ValueError(msg)
        seen.add(name)


@dataclass(frozen=True)
class BackendContribution:
    """A backend a plugin adds.

    Attributes:
        name: Backend name, a lowercase identifier such as ``"my_lab"``.
        adapter: ``"<module>:<attribute>"`` of a ``BaseBackend`` subclass or a factory that
            returns one, imported only when the worker builds the backend.
        manifest: The backend's API-side behavior. ``None`` makes the backend database-only.
        task_modules: Dotted module paths whose import registers the backend's calibration
            tasks, loaded as the backend's own tasks.
    """

    name: str
    adapter: str
    manifest: BackendManifest | None = None
    task_modules: tuple[str, ...] = ()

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


@dataclass(frozen=True)
class SchedulerContribution:
    """A scheduler plugin a plugin adds.

    Attributes:
        name: Scheduler plugin name, such as ``"my-lab-1q"``.
        target: ``"<module>:<attribute>"`` of a scheduler plugin instance, or of a class or
            factory that builds one without arguments.
    """

    name: str
    target: str

    def __post_init__(self) -> None:
        """Reject a malformed name or target.

        Raises:
            ValueError: The name or target is malformed.
        """
        _check_pattern("scheduler plugin name", self.name, _SLUG_PATTERN, "my-lab-1q")
        _check_reference(f"Scheduler plugin {self.name!r} target", self.target)


@dataclass(frozen=True)
class TaskContribution:
    """Calibration task modules a plugin adds to a backend another plugin or QDash provides.

    QDash imports the modules when it loads the tasks of ``backend``, after the backend's own
    task modules; a module that is also one of the backend's own is loaded only once, as its
    own. A plugin adds tasks to a backend it contributes itself with
    ``BackendContribution.task_modules`` instead.

    Attributes:
        backend: Name of the backend the tasks run on, such as ``"qubex"``.
        modules: Dotted module paths whose import registers the tasks, such as
            ``("my_lab_tasks.qubex",)``.
    """

    backend: str
    modules: tuple[str, ...]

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


@dataclass(frozen=True)
class HookContribution:
    """A hook a plugin adds.

    Attributes:
        name: Hook name, unique within the plugin, such as ``"notify-slack"``.
        target: ``"<module>:<attribute>"`` of the hook callable or listener object.
        events: Names of the events the hook receives; empty receives every event.
    """

    name: str
    target: str
    events: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject a malformed name, target, or event list.

        Raises:
            ValueError: A value is malformed.
        """
        _check_pattern("hook name", self.name, _SLUG_PATTERN, "notify-slack")
        _check_reference(f"Hook {self.name!r} target", self.target)
        if not isinstance(self.events, tuple):
            msg = f"Hook {self.name!r} events must be a tuple of event names"
            raise TypeError(msg)
        for event in self.events:
            if not isinstance(event, str) or not event.strip():
                msg = f"Hook {self.name!r} event {event!r} must be a non-empty string"
                raise ValueError(msg)


@dataclass(frozen=True)
class PluginSpec:
    """What one plugin contributes to QDash.

    Attributes:
        id: Plugin identifier, equal to the name of its ``qdash.plugins`` entry point, such as
            ``"my-lab"``.
        name: Human-readable plugin name.
        version: The plugin's own release version.
        sdk_api_version: The ``qdash-plugin-sdk`` contract version the plugin was built
            against, as a literal such as ``"1.12.0"``. Required: QDash refuses a plugin whose
            version it cannot honor. A plugin distributed on its own must not assign the
            imported ``PLUGIN_SDK_API_VERSION``, which follows the installed SDK.
        description: One-sentence summary.
        backends: Backends the plugin adds; names must be unique.
        tasks: Task modules the plugin adds to backends it does not contribute itself; at
            most one entry per backend.
        schedulers: Scheduler plugins the plugin adds; names must be unique.
        hooks: Hooks the plugin adds; names must be unique.
    """

    id: str
    name: str
    version: str
    sdk_api_version: str
    description: str = ""
    backends: tuple[BackendContribution, ...] = ()
    tasks: tuple[TaskContribution, ...] = ()
    schedulers: tuple[SchedulerContribution, ...] = ()
    hooks: tuple[HookContribution, ...] = ()

    def __post_init__(self) -> None:
        """Reject malformed metadata and duplicate or mistyped contributions.

        Raises:
            ValueError: A value is malformed, or two contributions of a kind share a name.
            TypeError: A contribution list is not a tuple of its contribution type.
            PluginCompatibilityError: ``sdk_api_version`` is not ``MAJOR.MINOR.PATCH``.
        """
        _check_pattern("plugin id", self.id, _SLUG_PATTERN, "my-lab")
        for field, value in (("name", self.name), ("version", self.version)):
            if not isinstance(value, str) or not value.strip():
                msg = f"Plugin {self.id!r} {field} must be a non-empty string"
                raise ValueError(msg)
        if not isinstance(self.description, str):
            msg = f"Plugin {self.id!r} description must be a string"
            raise TypeError(msg)
        parse_semver(self.sdk_api_version)
        contributions: tuple[tuple[str, tuple[object, ...], type], ...] = (
            ("backend", self.backends, BackendContribution),
            ("task", self.tasks, TaskContribution),
            ("scheduler plugin", self.schedulers, SchedulerContribution),
            ("hook", self.hooks, HookContribution),
        )
        for kind, items, item_type in contributions:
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
                    "list the modules in its BackendContribution.task_modules instead"
                )
                raise ValueError(msg)
        _check_unique(
            self.id, "scheduler plugin", [scheduler.name for scheduler in self.schedulers]
        )
        _check_unique(self.id, "hook", [hook.name for hook in self.hooks])
