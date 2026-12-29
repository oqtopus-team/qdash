"""Load the calibration tasks of one backend on first use and look them up.

:func:`backend_tasks` is the only task lookup of the workflow: it returns the task classes of a
backend by name and loads them first when needed. Importing a task module, or this package,
adds nothing to it, so a process that runs a non-Qubex backend never imports ``qubex``.

A backend is loaded from its task sources in this order, and a later source replaces a task of
the same name from an earlier one:

1. The plugin sources, which ``qdash.common.plugins.task_sources`` orders for the worker and
   the API alike: the backend's own ``task_modules``, then those of its ``plugins.yaml`` entry,
   then the ``TaskSpec`` modules of other plugins.
2. The backend's ``CALIB_TASKS_EXTRA_PATHS`` directories (see ``calibtasks/extensions.py``).

``qdash.plugin_sdk.task_discovery`` decides which classes a module contributes.

A backend whose manifest sets ``inherits_tasks_from`` then borrows the lender's tasks it does
not define itself: the ones ``plugins.yaml`` lists for it, or every task of the lender when it
has no list, minus its ``disabled_tasks``. The lender is loaded completely first, so a borrower
runs a replacement of a lender task, and the result is the same whichever backend loads first.

Finally each of the backend's own task modules that defines a callable
``on_tasks_loaded(backend: str) -> None`` is called with the backend name, in declaration
order. A task class the hook adds to its module joins the backend's tasks. When a hook raises,
the changes the hooks made to the plugins' task modules are undone (see
``qdash.plugin_sdk.module_state``), so the next attempt starts as the first one did. The lock is
re-entrant, so a hook may load another backend.

The tasks are published at once after every step succeeded. A malformed ``plugins.yaml``
``task_modules`` entry raises ``ValueError`` before any module is imported, and a plugin module
that fails to import raises; ``ImportError`` gains the backend and module in its message.
Nothing is published then, and the next call tries again. A custom module that fails is logged
and left out instead, so a mistake in one local file does not stop the backend.

A module may define a task for another backend than the one it is loaded for. That task joins
the other backend's tasks when no source of that backend defines its name; it takes precedence
over a borrowed task, and of two backends that contribute the same name, the one whose name
sorts last wins. Every publication derives the tasks of all loaded backends again from what each
one defines, so the result depends on which backends are loaded, never on their order.
"""

from __future__ import annotations

import importlib
import logging
import sys
import threading
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from qdash.common.config.plugins import load_plugins_config, resolve_inherited_tasks
from qdash.common.plugins import (
    is_dotted_identifier,
    iter_backend_specs,
    iter_task_specs,
    plugin_origin,
)
from qdash.common.plugins.task_sources import TaskSource, TaskSourceKind, order_task_sources
from qdash.plugin_sdk.module_state import is_within, module_state_restored_on_error
from qdash.plugin_sdk.task_discovery import find_module_tasks, import_task_submodules
from qdash.repository.plugin_services import ensure_server_services
from qdash.workflow.calibtasks.extensions import import_custom_modules

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping
    from pathlib import Path

    from qdash.plugin_sdk import BaseTask

logger = logging.getLogger(__name__)

_TASKS_LOADED_HOOK: Final = "on_tasks_loaded"

TaskClasses = dict[str, "type[BaseTask]"]


@dataclass(frozen=True)
class _LoadedBackend:
    """What the sources and hooks of one backend define.

    ``contributed`` holds the tasks they define for other backends, by backend, and ``lender``
    is the backend the tasks it lacks are borrowed from.
    """

    tasks: TaskClasses
    contributed: Mapping[str, TaskClasses]
    lender: str | None


# Re-entrant, because loading a backend loads its lender and may run a hook that loads another.
_load_lock: Final = threading.RLock()
# The tasks of each loaded backend. A mapping is replaced as a whole, never changed, so a reader
# needs no lock.
_published: dict[str, TaskClasses] = {}
# What each published backend defines, from which ``_published`` is derived.
_definitions: dict[str, _LoadedBackend] = {}
# Backends being loaded, outermost first; only the thread holding the lock changes it.
_loading: list[str] = []


def backend_tasks(backend: str) -> Mapping[str, type[BaseTask]]:
    """Return the task classes of ``backend`` by name, loading them on first use.

    A backend without any task source has none.

    Raises:
        ValueError: The backend's task sources are malformed or ambiguous, or it inherits
            tasks, directly or through other backends, from itself.
        ImportError: A plugin task module of the backend cannot be imported.
    """
    ensure_backend_tasks_loaded(backend)
    return MappingProxyType(_published[backend])


def ensure_backend_tasks_loaded(backend: str) -> None:
    """Load and publish the tasks of ``backend`` once per process.

    Concurrent callers wait for the first one. QDash's server services are installed before any
    plugin task module is imported. Raises what :func:`backend_tasks` raises.
    """
    if backend in _published:
        return
    with _load_lock:
        if backend in _published:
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
            _load(backend)
        finally:
            _loading.pop()


def resolve_plugin_sources(backend: str) -> tuple[TaskSource, ...]:
    """Return the plugin task sources of ``backend`` in load order.

    Raises:
        ValueError: ``plugins.yaml`` is invalid or names a malformed task module.
    """
    definition = load_plugins_config().backends.get(backend)
    configured = [] if definition is None else definition.task_modules
    for module in configured:
        if not is_dotted_identifier(module):
            msg = (
                f"Backend {backend!r} task module {module!r} is malformed: expected a dotted "
                "Python module path, such as 'my_lab.tasks'"
            )
            raise ValueError(msg)
    return order_task_sources(
        backend,
        backend_specs=iter_backend_specs(),
        configured_modules=configured,
        task_specs=iter_task_specs(),
    )


def _load(backend: str) -> None:
    """Resolve the tasks of ``backend`` from every source, then publish them."""
    sources = resolve_plugin_sources(backend)
    plugin_modules = [module for source in sources for module in source.modules]
    scope = _declared_task_modules()
    for source in sources:
        for module in source.modules:
            with module_state_restored_on_error(scope):
                _import_plugin_module(backend, module, source)
    custom_modules, failed = import_custom_modules(backend, scope)
    names = [*plugin_modules, *(module.name for module in custom_modules)]
    # Every import comes before the first discovery, which leaves out what failed modules define.
    failed |= import_task_submodules(names, {*names, *scope})

    staged: dict[str, TaskClasses] = {}
    for name in plugin_modules:
        others = _others(names, name)
        _stage(
            staged,
            find_module_tasks(name, backend, other_sources=others, failed_modules=failed),
        )
    for custom in custom_modules:
        try:
            found = find_module_tasks(
                custom.name,
                backend,
                other_sources=_others(names, custom.name),
                failed_modules=failed,
            )
        except Exception:  # A local file must not stop the backend, however it is malformed.
            logger.exception("Skipping custom calibration task module %s", custom.path)
            continue
        _report_custom_tasks(backend, custom.path, found, staged)
        _stage(staged, found)

    lender = _lender_of(backend)
    if lender is not None:
        ensure_backend_tasks_loaded(lender)
    own_modules = [
        module
        for source in sources
        if source.kind is TaskSourceKind.OWN
        for module in source.modules
    ]
    tasks = staged.pop(backend, {})
    # A hook may load another backend, whose newly imported modules must stay.
    with module_state_restored_on_error(own_modules, also_restored=scope):
        tasks.update(_run_tasks_loaded_hooks(backend, own_modules, failed))
        _publish(backend, _LoadedBackend(tasks, staged, lender))
    _report_missing_tasks(backend, lender)


def _publish(backend: str, definition: _LoadedBackend) -> None:
    """Add ``backend`` and derive the tasks of every loaded backend from all definitions."""
    loaded = {name: _definitions[name] for name in _published if name in _definitions}
    loaded[backend] = definition
    defined = {name: _defined_tasks(name, loaded) for name in loaded}
    views: dict[str, TaskClasses] = {}

    def view(name: str) -> TaskClasses:
        if name not in views:
            tasks = dict(defined[name])
            lender = loaded[name].lender
            if lender in loaded:
                lent = view(lender)
                # Without a task list only the lender's own tasks are borrowed, not the ones it
                # borrows itself.
                for task_name in resolve_inherited_tasks(name, defined[lender]):
                    if task_name in lent:
                        tasks.setdefault(task_name, lent[task_name])
            views[name] = tasks
        return views[name]

    for name in loaded:
        view(name)
    _definitions[backend] = definition
    _published.update(views)


def _defined_tasks(backend: str, loaded: Mapping[str, _LoadedBackend]) -> TaskClasses:
    """Return the tasks ``backend`` defines, then the ones other loaded backends add to it."""
    added: TaskClasses = {}
    for name in sorted(loaded):
        for task_name, task in loaded[name].contributed.get(backend, {}).items():
            replaced = added.get(task_name)
            if replaced is not None and task_name not in loaded[backend].tasks:
                logger.warning(
                    "Task %s of backend %r from %s, loaded for backend %r, replaces %s",
                    task_name,
                    backend,
                    task.__module__,
                    name,
                    replaced.__module__,
                )
            added[task_name] = task
    tasks = dict(loaded[backend].tasks)
    for task_name, task in added.items():
        tasks.setdefault(task_name, task)
    return tasks


def _declared_task_modules() -> set[str]:
    """Return the plugin task modules of every backend.

    A failed import or hook must leave all of them unchanged, not only those of its backend:
    another backend, such as the lender, reads its modules when it loads.
    """
    return {
        *(module for _, spec in iter_backend_specs() for module in spec.task_modules),
        *(module for _, spec in iter_task_specs() for module in spec.modules),
        *(
            module
            for definition in load_plugins_config().backends.values()
            for module in definition.task_modules
        ),
    }


def _others(names: Iterable[str], name: str) -> set[str]:
    return {other for other in names if other != name}


def _stage(staged: dict[str, TaskClasses], tasks: Iterable[type[BaseTask]]) -> None:
    for task in tasks:
        staged.setdefault(task.backend, {})[task.name] = task


def _import_plugin_module(backend: str, module: str, source: TaskSource) -> None:
    """Import ``module``; on failure, forget the modules of its package it newly imported.

    The next attempt then runs a failed package again as a whole instead of mixing it with
    submodules of this attempt.
    """
    modules_before = set(sys.modules)
    try:
        importlib.import_module(module)
    except ImportError as error:
        _forget_import(module, modules_before)
        msg = f"Backend {backend!r} {_describe_source(source)} {module!r} could not be imported"
        raise ImportError(msg) from error
    except BaseException:
        _forget_import(module, modules_before)
        raise


def _forget_import(module: str, modules_before: set[str]) -> None:
    """Drop the modules imported since ``modules_before`` below the outermost new package."""
    parts = module.split(".")
    packages = (".".join(parts[: depth + 1]) for depth in range(len(parts)))
    root = next((package for package in packages if package not in modules_before), module)
    for name in set(sys.modules) - modules_before:
        if is_within(name, root):
            sys.modules.pop(name, None)


def _describe_source(source: TaskSource) -> str:
    label = "task spec" if source.kind is TaskSourceKind.CONTRIBUTED else "task module"
    return label if source.plugin is None else f"{plugin_origin(source.plugin)} {label}"


def _report_custom_tasks(
    backend: str,
    path: Path,
    tasks: Iterable[type[BaseTask]],
    staged: Mapping[str, TaskClasses],
) -> None:
    """Log the tasks a custom module replaces and those it defines for another backend."""
    for task in tasks:
        replaced = staged.get(task.backend, {}).get(task.name)
        if replaced is not None and replaced is not task:
            logger.info(
                "Custom calibration task %s/%s from %s replaces %s.%s",
                task.backend,
                task.name,
                path,
                replaced.__module__,
                replaced.__qualname__,
            )
        if task.backend != backend:
            logger.warning(
                "Custom calibration task %s in %s is for backend %r but is under the %r "
                "directory; the API task catalog lists it under %r",
                task.name,
                path,
                task.backend,
                backend,
                backend,
            )


def _lender_of(backend: str) -> str | None:
    """The backend whose tasks ``backend``'s manifest says it inherits, or ``None``."""
    for _spec, backend_spec in iter_backend_specs():
        if backend_spec.name == backend and backend_spec.manifest is not None:
            return backend_spec.manifest.inherits_tasks_from
    return None


def _report_missing_tasks(backend: str, lender: str | None) -> None:
    """Log the tasks ``plugins.yaml`` lists for a borrower that nothing defines."""
    if lender is None:
        return
    for name in resolve_inherited_tasks(backend, ()):
        if name not in _published[backend]:
            logger.error(
                "plugins.yaml lists '%s' for the %s backend, but %s defines no such task",
                name,
                backend,
                lender,
            )


def _run_tasks_loaded_hooks(
    backend: str, own_modules: Iterable[str], failed_modules: Collection[str]
) -> TaskClasses:
    """Call ``on_tasks_loaded(backend)`` of each own task module that defines it.

    Returns the tasks of ``backend`` the hooks added to their modules.
    """
    added: TaskClasses = {}
    for module in own_modules:
        hook = getattr(sys.modules.get(module), _TASKS_LOADED_HOOK, None)
        if not callable(hook):
            continue
        before = set(find_module_tasks(module, backend, failed_modules=failed_modules))
        hook(backend)
        added.update(
            (task.name, task)
            for task in find_module_tasks(module, backend, failed_modules=failed_modules)
            if task not in before and task.backend == backend
        )
    return added
