"""Register the calibration tasks of one backend on first use.

Importing ``qdash.workflow.calibtasks`` registers no task, so a process that runs a
non-Qubex backend never imports ``qubex``. Every runtime entry point that reads
``BaseTask.registry[backend]`` calls ``ensure_backend_tasks_loaded(backend)`` first, which
registers the tasks of the backend's task sources in this order:

1. The backend's own tasks: the built-in fake tasks for ``fake``, and the
   ``qdash.calibtasks`` entry points named after the backend that the distribution
   providing the backend's ``qdash.backends`` entry point declares. The default workspace
   plugin ``qdash-qubex`` provides the ``qubex`` backend and its tasks this way.
2. The ``task_modules`` of the backend's ``backend.yaml`` entry, in the listed order.
3. The other ``qdash.calibtasks`` entry points named after the backend, so a pip-installed
   plugin provides tasks without a ``backend.yaml`` change.
4. The backend's ``CALIB_TASKS_EXTRA_PATHS`` directories.

A later source replaces a task of the same backend and name from an earlier one, so a site's
local directory always wins over a plugin, and a plugin over the backend's own task. ``fake``
first loads ``qubex`` completely, a no-op when it is already loaded, then its own sources, and
then routes the configured qubex tasks to the fake backend. The fake backend therefore borrows
a replacement of a qubex task, and the registry is the same whichever backend loads first.

Each ``task_modules`` module and entry point module, with its loaded submodules, registers
again the tasks it defines after its import, so the declared order holds even when an earlier
module imports a later one. A ``qdash.calibtasks`` entry point must name a module, not an
attribute.

A malformed ``task_modules`` entry or an entry point that names an attribute raises
``ValueError`` before any module is imported. A plugin module that fails to import rolls back
every registration the plugin modules made and raises; ``ImportError`` gains the backend and
module in its message. The backend then stays unloaded and the next call tries again.
"""

from __future__ import annotations

import importlib
import re
import sys
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Final

from qdash.common.config.backend import load_backend_config
from qdash.plugin_sdk import BaseTask
from qdash.workflow.backends.registry import is_dotted_identifier
from qdash.workflow.calibtasks.extensions import TASK_LOAD_LOCK, load_custom_tasks

if TYPE_CHECKING:
    from importlib.metadata import EntryPoint
    from types import ModuleType

ENTRY_POINT_GROUP: Final = "qdash.calibtasks"
_BACKEND_ENTRY_POINT_GROUP: Final = "qdash.backends"

_BUILTIN_TASK_PACKAGES: dict[str, tuple[str, ...]] = {
    "fake": ("qdash.workflow.calibtasks.fake",),
}
# Backends a backend loads completely, through ensure_backend_tasks_loaded, before its own
# sources: the fake backend borrows the qubex tasks.
_PREREQUISITE_BACKENDS: dict[str, tuple[str, ...]] = {
    "fake": ("qubex",),
}

_loaded_backends: set[str] = set()


@dataclass(frozen=True)
class _TaskModule:
    """A module a plugin source names for ``backend``, and where it was declared."""

    backend: str
    module: str
    source: str


def validate_task_module(backend: str, module: str) -> str:
    """Return ``module`` if it is a dotted Python module path, else raise ``ValueError``."""
    if not isinstance(module, str) or not is_dotted_identifier(module):
        msg = (
            f"Backend {backend!r} task module {module!r} is malformed: expected a dotted "
            "Python module path, such as 'my_lab.tasks'"
        )
        raise ValueError(msg)
    return module


def _configured_task_modules(backend: str) -> list[_TaskModule]:
    definition = load_backend_config().backends.get(backend)
    if definition is None:
        return []
    return [
        _TaskModule(backend, validate_task_module(backend, module), "task module")
        for module in definition.task_modules
    ]


def _distribution_name(entry_point: EntryPoint) -> str | None:
    """Return the normalized name of the distribution declaring ``entry_point``, if known."""
    dist = entry_point.dist
    return None if dist is None else re.sub(r"[-_.]+", "-", dist.name).lower()


def _backend_distributions(backend: str) -> set[str]:
    """Return the distributions that declare a ``qdash.backends`` entry point for ``backend``."""
    names = (
        _distribution_name(entry_point)
        for entry_point in entry_points(group=_BACKEND_ENTRY_POINT_GROUP, name=backend)
    )
    return {name for name in names if name is not None}


def _entry_point_task_modules(backend: str) -> tuple[list[_TaskModule], list[_TaskModule]]:
    """Return the ``qdash.calibtasks`` entry points named ``backend``, and no others.

    The first list holds the backend's own tasks, declared by the distribution that also
    provides the backend; the second holds every other plugin's tasks.
    """
    own_distributions = _backend_distributions(backend)
    own: list[_TaskModule] = []
    others: list[_TaskModule] = []
    for entry_point in entry_points(group=ENTRY_POINT_GROUP, name=backend):
        if entry_point.attr is not None:
            msg = (
                f"Backend {backend!r} {ENTRY_POINT_GROUP} entry point {entry_point.value!r} "
                f"names an attribute: a {ENTRY_POINT_GROUP} entry point must reference a "
                "Python module whose import registers tasks, such as 'my_lab.tasks'"
            )
            raise ValueError(msg)
        source = f"{ENTRY_POINT_GROUP} entry point"
        module = _TaskModule(backend, entry_point.module, source)
        is_own = _distribution_name(entry_point) in own_distributions
        (own if is_own else others).append(module)
    return own, others


def _is_within(name: str, root: str) -> bool:
    return name == root or name.startswith(f"{root}.")


def _register_classes_of(module: ModuleType) -> None:
    """Register the task classes ``module`` defines, in definition order.

    The criteria match ``BaseTask.__init_subclass__``: a class defined in the module whose
    ``name`` is not empty.
    """
    for value in vars(module).values():
        if (
            isinstance(value, type)
            and issubclass(value, BaseTask)
            and value.__module__ == module.__name__
        ):
            task_name = getattr(value, "name", value.__name__)
            if task_name:
                BaseTask.registry.setdefault(value.backend, {})[task_name] = value


def _reregister_module_tasks(module_name: str) -> None:
    """Register again the task classes of ``module_name`` and its loaded submodules.

    An earlier module may have imported this one, so its classes were registered then and a
    second import does not run ``BaseTask.__init_subclass__``. Re-registering keeps the
    declared order authoritative. Deeper submodules register first and the module itself last,
    as their imports finish, so a package overrides the submodules it imports.
    """
    loaded = [
        (name, module)
        for name, module in list(sys.modules.items())
        if _is_within(name, module_name)
    ]
    # sorted() is stable, so modules of equal depth keep their import order.
    for _, module in sorted(loaded, key=lambda item: -item[0].count(".")):
        _register_classes_of(module)


def _roll_back(
    before: dict[str, dict[str, type[BaseTask]]],
    modules_before: set[str],
    modules: list[_TaskModule],
) -> None:
    """Restore ``before`` and forget the modules the plugin modules newly imported.

    Forgotten modules are imported again on the next attempt, so each package runs its
    ``__init__`` again and every module registers its tasks again. A module counts when it
    lies under a declared plugin module or defines a dropped task; the forgotten tree starts
    at its outermost package that this attempt imported, so modules imported before stay
    cached.
    """
    new_modules = set(sys.modules) - modules_before
    seeds = {item.module for item in modules}
    for backend, tasks in BaseTask.registry.items():
        previous = before.get(backend, {})
        seeds.update(
            task_class.__module__
            for task_name, task_class in tasks.items()
            if previous.get(task_name) is not task_class
        )
    roots: set[str] = set()
    for seed in seeds:
        parts = seed.split(".")
        prefixes = (".".join(parts[: depth + 1]) for depth in range(len(parts)))
        root = next((prefix for prefix in prefixes if prefix in new_modules), None)
        if root is not None:
            roots.add(root)
    for name in new_modules:
        if any(_is_within(name, root) for root in roots):
            sys.modules.pop(name, None)
    BaseTask.registry.clear()
    BaseTask.registry.update(before)


def _import_plugin_modules(modules: list[_TaskModule]) -> None:
    """Import ``modules`` in order; on any failure, undo every registration they made."""
    before = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    modules_before = set(sys.modules)
    try:
        for item in modules:
            try:
                importlib.import_module(item.module)
            except ImportError as e:
                msg = (
                    f"Backend {item.backend!r} {item.source} {item.module!r} could not be imported"
                )
                raise ImportError(msg) from e
            _reregister_module_tasks(item.module)
    except BaseException:
        _roll_back(before, modules_before, modules)
        raise


def ensure_backend_tasks_loaded(backend: str) -> None:
    """Register the built-in, plugin, and custom tasks of ``backend`` once per process.

    Concurrent callers wait for the first one, and a backend counts as loaded only after every
    task source and the fake routing have finished.
    """
    if backend in _loaded_backends:
        return
    with TASK_LOAD_LOCK:
        if backend in _loaded_backends:
            return
        # Validate every entry before importing anything, so a typo fails without side effects.
        own_modules, entry_point_modules = _entry_point_task_modules(backend)
        plugin_modules = [*_configured_task_modules(backend), *entry_point_modules]
        # A prerequisite that is already loaded is left as it is, so its local overrides keep
        # winning whichever backend loads first. TASK_LOAD_LOCK is re-entrant.
        for prerequisite in _PREREQUISITE_BACKENDS.get(backend, ()):
            ensure_backend_tasks_loaded(prerequisite)
        for package in _BUILTIN_TASK_PACKAGES.get(backend, ()):
            importlib.import_module(package)
        _import_plugin_modules(own_modules)
        _import_plugin_modules(plugin_modules)
        load_custom_tasks(backends=frozenset({backend}))
        if backend == "fake":
            from qdash.workflow.calibtasks.fake import route_qubex_tasks_to_fake_backend

            route_qubex_tasks_to_fake_backend()
        _loaded_backends.add(backend)
