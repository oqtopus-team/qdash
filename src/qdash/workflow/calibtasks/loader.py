"""Register the calibration tasks of one backend on first use.

Importing ``qdash.workflow.calibtasks`` registers no task, so a process that runs a
non-Qubex backend never imports ``qubex``. Every runtime entry point that reads
``BaseTask.registry[backend]`` calls ``ensure_backend_tasks_loaded(backend)`` first, which
registers the tasks of the backend's task sources in this order:

1. The backend's own tasks: the ``task_modules`` of the ``BackendSpec`` of the
   ``qdash.plugins`` plugin that provides the backend. QDash core builds in no task package;
   the workspace plugins ``qdash-qubex`` and ``qdash-qubex-emulator`` provide the ``qubex``
   and ``qubex_emulator`` backends and their tasks this way.
2. The ``task_modules`` of the backend's ``plugins.yaml`` entry, in the listed order.
3. The ``modules`` of every ``TaskSpec`` of other ``qdash.plugins`` plugins for the
   backend, in plugin id order, so an installed plugin adds tasks without a ``plugins.yaml``
   change. A module that is also one of the backend's own is skipped here.
4. The backend's ``CALIB_TASKS_EXTRA_PATHS`` directories.

A later source replaces a task of the same backend and name from an earlier one, so a site's
local directory always wins over a plugin, and a plugin over the backend's own task.

After every source has loaded, a backend whose manifest sets ``inherits_tasks_from`` borrows
the lender's tasks with :func:`inherit_backend_tasks`: the lender is loaded completely, a no-op
when it is already loaded, and each borrowed task the backend does not define itself is routed
to the lender's class of that name. The borrowed tasks are the ones ``plugins.yaml`` lists for
the backend, or every task the lender defines when the backend has no list, minus its
``disabled_tasks``. The borrower
therefore runs a replacement of a lender task, and the registry is the same whichever backend
loads first; ``qubex_emulator`` borrows the ``qubex`` tasks this way.

Then each of the backend's own task modules that defines a callable
``on_tasks_loaded(backend: str) -> None`` is called with the backend name, in declaration
order. ``TASK_LOAD_LOCK`` is re-entrant, so a hook may call ``ensure_backend_tasks_loaded``
for another backend.

Each plugin task module, with its loaded submodules, registers again the tasks it defines
after its import, so the declared order holds even when an earlier module imports a later one.
A module's tasks are the named ``BaseTask`` subclasses among its attributes and the tasks
``qdash.plugin_sdk.make_task`` and ``calibration_task`` built for it, which a module attribute
need not name, registered in the order they were defined.

A malformed ``plugins.yaml`` ``task_modules`` entry raises ``ValueError`` before any module is
imported. A plugin module that fails to import rolls back
every registration the plugin modules made and raises; ``ImportError`` gains the backend and
module in its message. The backend then stays unloaded and the next call tries again.
"""

from __future__ import annotations

import importlib
import logging
import sys
from dataclasses import dataclass
from typing import Final

from qdash.common.config.plugins import load_plugins_config, resolve_inherited_tasks
from qdash.common.plugins import (
    iter_backend_specs,
    iter_task_specs,
    plugin_origin,
)
from qdash.plugin_sdk import BaseTask
from qdash.repository.plugin_services import ensure_server_services
from qdash.workflow.backends.registry import is_dotted_identifier
from qdash.workflow.calibtasks.extensions import (
    TASK_LOAD_LOCK,
    ModuleTasksSnapshot,
    load_custom_tasks,
    register_module_tasks,
    restore_module_tasks,
    snapshot_module_tasks,
)

logger = logging.getLogger(__name__)

_TASKS_LOADED_HOOK: Final = "on_tasks_loaded"

_loaded_backends: set[str] = set()
# Backends being loaded, outermost first; only the thread holding TASK_LOAD_LOCK changes it.
_loading: list[str] = []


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
    definition = load_plugins_config().backends.get(backend)
    if definition is None:
        return []
    return [
        _TaskModule(backend, validate_task_module(backend, module), "task module")
        for module in definition.task_modules
    ]


def _plugin_task_modules(backend: str) -> tuple[list[_TaskModule], list[_TaskModule]]:
    """Return the ``qdash.plugins`` task modules of ``backend``: its own, then the others.

    The first list holds the ``task_modules`` of the backend's ``BackendSpec``; the
    second the ``modules`` of the ``TaskSpec`` entries for the backend. A module is
    kept once, at its first position, and a module in the first list is dropped from the
    second.
    """
    own = _deduplicated(
        [
            _TaskModule(backend, module, f"{plugin_origin(spec)} task module")
            for spec, backend_spec in iter_backend_specs()
            if backend_spec.name == backend
            for module in backend_spec.task_modules
        ]
    )
    others = [
        _TaskModule(backend, module, f"{plugin_origin(spec)} task spec")
        for spec, task_spec in iter_task_specs()
        if task_spec.backend == backend
        for module in task_spec.modules
    ]
    own_names = {item.module for item in own}
    # A module that is also the backend's own must not load again after plugins.yaml's
    # task_modules, or it would replace the tasks those modules override.
    others = [item for item in _deduplicated(others) if item.module not in own_names]
    return own, others


def _deduplicated(modules: list[_TaskModule]) -> list[_TaskModule]:
    """Keep the first declaration of each module, so a module is imported once per list."""
    seen: set[str] = set()
    unique: list[_TaskModule] = []
    for item in modules:
        if item.module not in seen:
            seen.add(item.module)
            unique.append(item)
    return unique


def _is_within(name: str, root: str) -> bool:
    return name == root or name.startswith(f"{root}.")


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
        register_module_tasks(module)


def _roll_back(
    before: dict[str, dict[str, type[BaseTask]]],
    modules_before: set[str],
    module_tasks_before: ModuleTasksSnapshot,
    modules: list[_TaskModule],
) -> None:
    """Restore ``before`` and forget the modules the plugin modules newly imported.

    The function-built task records of the modules that stay loaded are restored too, so
    registering such a module again does not bring back a task the failed import built.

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
    restore_module_tasks(module_tasks_before)


def _import_plugin_modules(modules: list[_TaskModule]) -> None:
    """Import ``modules`` in order; on any failure, undo every registration they made."""
    before = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    modules_before = set(sys.modules)
    module_tasks_before = snapshot_module_tasks()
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
        _roll_back(before, modules_before, module_tasks_before, modules)
        raise


def _lender_of(backend: str) -> str | None:
    """The backend whose tasks ``backend``'s manifest says it inherits, or ``None``."""
    for _spec, backend_spec in iter_backend_specs():
        if backend_spec.name == backend and backend_spec.manifest is not None:
            return backend_spec.manifest.inherits_tasks_from
    return None


def inherit_backend_tasks(backend: str) -> None:
    """Route each borrowed task of ``backend`` without its own class to its lender's class.

    The lender is the backend its manifest names in ``inherits_tasks_from``; a backend
    without one inherits nothing. The borrowed tasks are those ``resolve_inherited_tasks``
    names: the backend's ``plugins.yaml`` list, or every task the lender defines when the
    backend has none, minus its ``disabled_tasks``. The lender is loaded first, so a task that replaces a
    lender task is routed too. Running it again re-routes borrowed entries to the lender's
    current classes and keeps the classes that declare ``backend`` themselves.
    """
    lender = _lender_of(backend)
    if lender is None:
        return
    ensure_backend_tasks_loaded(lender)
    lender_registry = BaseTask.registry.get(lender, {})
    registry = BaseTask.registry.setdefault(backend, {})
    # Only the lender's own classes are borrowed: inheritance does not chain.
    lender_own = [name for name, task in lender_registry.items() if task.backend == lender]
    for task_name in resolve_inherited_tasks(backend, lender_own):
        current = registry.get(task_name)
        if current is not None and current.backend == backend:
            continue
        lent = lender_registry.get(task_name)
        if lent is None:
            logger.error(
                "plugins.yaml lists '%s' for the %s backend, but %s defines no such task",
                task_name,
                backend,
                lender,
            )
            continue
        registry[task_name] = lent


def _run_tasks_loaded_hooks(backend: str, own_modules: list[_TaskModule]) -> None:
    """Call ``on_tasks_loaded(backend)`` of each own task module that defines it."""
    for item in own_modules:
        hook = getattr(sys.modules.get(item.module), _TASKS_LOADED_HOOK, None)
        if callable(hook):
            hook(backend)


def ensure_backend_tasks_loaded(backend: str) -> None:
    """Register the own, plugin, and custom tasks of ``backend`` once per process.

    Concurrent callers wait for the first one, and a backend counts as loaded only after every
    task source, the inherited tasks, and every ``on_tasks_loaded`` hook have finished. QDash's
    server services are installed before any plugin task module is imported.

    Raises:
        ValueError: The backend inherits tasks, directly or through other backends, from
            itself.
    """
    if backend in _loaded_backends:
        return
    with TASK_LOAD_LOCK:
        if backend in _loaded_backends:
            return
        if backend in _loading:
            chain = " -> ".join([*_loading[_loading.index(backend) :], backend])
            msg = (
                f"Cyclic task inheritance: {chain}. Remove inherits_tasks_from from one of "
                "these backend manifests"
            )
            raise ValueError(msg)
        ensure_server_services()
        _loading.append(backend)
        try:
            # Validate every entry before importing anything, so a typo fails without side
            # effects.
            own_modules, contributed_modules = _plugin_task_modules(backend)
            plugin_modules = [*_configured_task_modules(backend), *contributed_modules]
            _import_plugin_modules(own_modules)
            _import_plugin_modules(plugin_modules)
            load_custom_tasks(backends=frozenset({backend}))
            inherit_backend_tasks(backend)
            _run_tasks_loaded_hooks(backend, own_modules)
            _loaded_backends.add(backend)
        finally:
            _loading.pop()
