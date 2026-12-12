"""Load custom calibration tasks from directories outside the built-in task package.

``CALIB_TASKS_EXTRA_PATHS`` lists directories, separated by ``os.pathsep``, that mirror the
built-in layout: ``<root>/<backend>/**/<module>.py``. Importing a module registers its
``BaseTask`` subclasses in ``BaseTask.registry`` through ``BaseTask.__init_subclass__``, so
custom tasks sit next to the built-in tasks without replacing ``calibtasks/``.
``ensure_backend_tasks_loaded`` in ``calibtasks/loader.py`` calls ``load_custom_tasks`` for
the directories of one backend once its built-in tasks are registered, so a process sees the
custom tasks of every backend it runs without importing the directories of other backends.

Loading rules:

- ``backends`` limits loading to the named backend directories; ``None`` loads all of them.
- Roots load in the listed order, and the modules of a backend directory in the order of
  their relative path components, as the API catalog parses them. A task whose backend and
  name are already registered replaces the earlier class, built-in or custom, so the last
  definition wins. Each replacement is logged.
- A root that does not exist is skipped with an info log. A root without backend
  directories loads nothing.
- Each root is imported as its own synthetic package named ``_qdash_calibtasks_ext_<hash>``,
  derived from the resolved root path. Custom modules therefore never collide with
  ``qdash.workflow.calibtasks.*`` or with another root, and a module can import its siblings
  with relative imports. Directories need no ``__init__.py``.
- Hidden entries, ``__pycache__``, and names that start with ``_`` are not imported
  directly; a task module may still import its private helpers. Names that are not valid
  Python identifiers are skipped with a warning.
- A module that fails to import is logged with its traceback, and its registrations are rolled
  back together with any custom module it imported, so a healthy sibling it pulled in still
  loads on its own turn. Loading continues with the next module; the failed one is not
  retried.
- A module that an earlier module imported during the same call registers its own tasks
  again when its turn comes, so the winner follows path order even across relative imports.
- Calling the loader again imports only modules it has not imported or tried before, so it
  is idempotent.
- Loading holds ``TASK_LOAD_LOCK``, so concurrent calls run one after another and each
  returns only once the registry holds the tasks it loaded.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.common.config.path_resolver import (
    is_extension_module_name,
    resolve_extra_calibtasks_paths,
)
from qdash.plugin_sdk import BaseTask
from qdash.plugin_sdk.functional import MODULE_TASKS_ATTRIBUTE, module_task_classes

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence
    from types import ModuleType

logger = logging.getLogger(__name__)

EXTENSION_PACKAGE_PREFIX: Final = "_qdash_calibtasks_ext_"

# Serializes task registration: a thread must not see a module in ``sys.modules`` before its
# tasks are registered, nor have its registrations undone by another thread's rollback.
# Re-entrant so a module imported under the lock may load tasks itself.
TASK_LOAD_LOCK: Final = threading.RLock()

# Modules that raised on import; never retried in this process.
_failed_modules: set[str] = set()


@dataclass(frozen=True)
class TaskRegistration:
    """A task class a custom module registered, and the class it replaced, if any."""

    backend: str
    name: str
    module: str
    replaced: str | None = None


@dataclass
class CustomTaskLoad:
    """Outcome of one ``load_custom_tasks`` call."""

    roots: list[Path] = field(default_factory=list)
    missing_roots: list[Path] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    registrations: list[TaskRegistration] = field(default_factory=list)
    failed_modules: dict[str, str] = field(default_factory=dict)

    @property
    def overrides(self) -> list[TaskRegistration]:
        """Registrations that replaced an already registered class."""
        return [item for item in self.registrations if item.replaced is not None]


def extension_package_name(root: Path) -> str:
    """Return the synthetic package name under which ``root`` is imported."""
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return f"{EXTENSION_PACKAGE_PREFIX}{digest}"


def load_custom_tasks(
    paths: Sequence[Path] | None = None, *, backends: Collection[str] | None = None
) -> CustomTaskLoad:
    """Import custom task modules and register their tasks next to the built-in ones.

    Parameters
    ----------
    paths : Sequence[Path] | None
        Task directories to load, in order. Defaults to ``CALIB_TASKS_EXTRA_PATHS``.
    backends : Collection[str] | None
        Backend directories to load under each root. Defaults to every backend directory.

    Returns
    -------
    CustomTaskLoad
        The modules imported by this call, the tasks they registered or replaced, and
        the roots and modules that could not be loaded.

    Notes
    -----
    Load the built-in tasks of a backend first, as ``ensure_backend_tasks_loaded`` does;
    a built-in module imported afterwards registers its classes over the custom ones.
    A backend whose manifest sets ``inherits_tasks_from``, such as ``qubex_emulator``, borrows
    its lender's classes when ``ensure_backend_tasks_loaded`` loads it. A caller that loads
    more tasks later and needs it to borrow a replaced lender class calls
    ``qdash.workflow.calibtasks.inherit_backend_tasks`` afterwards.

    """
    if paths is None:
        roots = resolve_extra_calibtasks_paths()
    else:
        roots = tuple(dict.fromkeys(Path(path).expanduser().resolve() for path in paths))
    with TASK_LOAD_LOCK:
        load = CustomTaskLoad()
        modules_at_start = set(sys.modules)
        for root in roots:
            if not root.is_dir():
                logger.info("Custom calibration task directory %s does not exist; skipping", root)
                load.missing_roots.append(root)
                continue
            load.roots.append(root)
            package = _ensure_root_package(root)
            for backend, module_name, source in _iter_task_modules(root, package, backends):
                if module_name in _failed_modules:
                    continue
                if module_name not in sys.modules:
                    _import_task_module(backend, module_name, source, load)
                elif module_name not in modules_at_start:
                    # An earlier module imported this one during this call, so its classes
                    # registered before that module's own; register them again in path order.
                    _reregister_module_tasks(backend, module_name, source, load)
        if load.modules:
            logger.info(
                "Loaded %d custom calibration task module(s) registering %d task(s)",
                len(load.modules),
                len(load.registrations),
            )
    return load


def _ensure_root_package(root: Path) -> str:
    """Register a namespace-like package whose search path is ``root`` and return its name."""
    name = extension_package_name(root)
    if name not in sys.modules:
        spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
        spec.submodule_search_locations = [str(root)]
        sys.modules[name] = importlib.util.module_from_spec(spec)
    return name


def _is_public_entry(name: str, path: Path) -> bool:
    """Return whether an entry is meant to be loaded, warning about unusable names."""
    if is_extension_module_name(name):
        return True
    if not name.startswith(("_", ".")):
        logger.warning("Skipping custom calibration task path %s: not a Python identifier", path)
    return False


def _iter_task_modules(
    root: Path, package: str, backends: Collection[str] | None = None
) -> Iterator[tuple[str, str, Path]]:
    """Yield ``(backend, module name, file)`` for each task module under ``root``.

    ``backends`` limits the walk to the named backend directories.

    Modules of a backend come in the order of their relative path components, the order in
    which the API catalog parses them, so both keep the same last definition of a task.
    """
    for backend_dir in sorted(root.iterdir()):
        if not backend_dir.is_dir() or not _is_public_entry(backend_dir.name, backend_dir):
            continue
        backend = backend_dir.name
        if backends is not None and backend not in backends:
            continue
        modules: list[tuple[tuple[str, ...], Path]] = []
        for directory, dirnames, filenames in os.walk(backend_dir):
            current = Path(directory)
            dirnames[:] = [name for name in dirnames if _is_public_entry(name, current / name)]
            relative = current.relative_to(backend_dir).parts
            for filename in filenames:
                source = current / filename
                if source.suffix == ".py" and _is_public_entry(source.stem, source):
                    modules.append(((*relative, filename), source))
        for parts, source in sorted(modules):
            module_parts = (*parts[:-1], source.stem)
            yield backend, ".".join((package, backend, *module_parts)), source


def _snapshot_registry() -> dict[str, dict[str, type[BaseTask]]]:
    return {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}


def _import_task_module(backend: str, module_name: str, source: Path, load: CustomTaskLoad) -> None:
    """Import one module and record what it registered; roll back if it fails."""
    before = _snapshot_registry()
    modules_before = set(sys.modules)
    module_tasks_before = snapshot_module_tasks()
    try:
        importlib.import_module(module_name)
    except Exception as exc:
        logger.exception("Failed to load custom calibration task module %s", source)
        _failed_modules.add(module_name)
        # Forget every custom module this import pulled in: their registrations are rolled
        # back below, so a sibling must be imported again on its own turn to register.
        for name in set(sys.modules) - modules_before:
            if name.startswith(EXTENSION_PACKAGE_PREFIX):
                sys.modules.pop(name, None)
        BaseTask.registry.clear()
        BaseTask.registry.update(before)
        restore_module_tasks(module_tasks_before)
        load.failed_modules[module_name] = f"{type(exc).__name__}: {exc}"
        return
    _record_registrations(backend, module_name, source, before, load)


def register_module_tasks(module: ModuleType) -> None:
    """Register again the task classes ``module`` defines, in definition order.

    Uses the criteria of ``BaseTask.__init_subclass__``: a class defined in the module
    whose ``name`` is not empty. The classes are the module's attributes and the tasks
    ``qdash.plugin_sdk.make_task`` and ``calibration_task`` built for it, which no module
    attribute need name, ordered by when each class was created, so the later of two
    tasks with one name wins however each was built.
    """
    attributes = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, BaseTask)
        and value.__module__ == module.__name__
    ]
    classes = {id(value): value for value in [*attributes, *module_task_classes(module)]}
    for value in sorted(classes.values(), key=lambda task: task.__qdash_definition_order__):
        task_name = getattr(value, "name", value.__name__)
        if task_name:
            BaseTask.registry.setdefault(value.backend, {})[task_name] = value


ModuleTasksSnapshot = dict[str, dict[object, object]]


def snapshot_module_tasks() -> ModuleTasksSnapshot:
    """Return a copy of the function-built task records of every loaded module."""
    snapshot: ModuleTasksSnapshot = {}
    for name, namespace in _module_namespaces():
        tasks = namespace.get(MODULE_TASKS_ATTRIBUTE)
        if isinstance(tasks, dict):
            snapshot[name] = dict(tasks)
    return snapshot


def _module_namespaces() -> list[tuple[str, dict[str, object]]]:
    """Return the namespace of each loaded module; ``None`` entries that block imports have none."""
    namespaces: list[tuple[str, dict[str, object]]] = []
    for name, module in list(sys.modules.items()):
        namespace = getattr(module, "__dict__", None)
        if isinstance(namespace, dict):
            namespaces.append((name, namespace))
    return namespaces


def restore_module_tasks(snapshot: ModuleTasksSnapshot) -> None:
    """Undo the function-built task records made since ``snapshot``.

    A failed import may have built tasks for a module loaded before it, with
    ``make_task(..., module=...)``; without this, registering that module again would bring
    the rolled-back tasks back.
    """
    for name, namespace in _module_namespaces():
        tasks = namespace.get(MODULE_TASKS_ATTRIBUTE)
        if not isinstance(tasks, dict):
            continue
        if name in snapshot:
            tasks.clear()
            tasks.update(snapshot[name])
        else:
            del namespace[MODULE_TASKS_ATTRIBUTE]


def _reregister_module_tasks(
    backend: str, module_name: str, source: Path, load: CustomTaskLoad
) -> None:
    """Register again the task classes ``module_name`` defines and record the changes."""
    before = _snapshot_registry()
    register_module_tasks(sys.modules[module_name])
    _record_registrations(backend, module_name, source, before, load)


def _record_registrations(
    backend: str,
    module_name: str,
    source: Path,
    before: dict[str, dict[str, type[BaseTask]]],
    load: CustomTaskLoad,
) -> None:
    """Record and log what changed in the registry since ``before`` for one module."""
    load.modules.append(module_name)
    for task_backend, tasks in BaseTask.registry.items():
        previous = before.get(task_backend, {})
        for task_name, task_class in tasks.items():
            replaced = previous.get(task_name)
            if replaced is task_class:
                continue
            replaced_name = (
                None if replaced is None else f"{replaced.__module__}.{replaced.__qualname__}"
            )
            load.registrations.append(
                TaskRegistration(task_backend, task_name, module_name, replaced_name)
            )
            if replaced_name is not None:
                logger.info(
                    "Custom calibration task %s/%s from %s replaces %s",
                    task_backend,
                    task_name,
                    source,
                    replaced_name,
                )
            if task_backend != backend:
                logger.warning(
                    "Custom calibration task %s in %s registers for backend %r but is under "
                    "the %r directory; the API task catalog lists it under %r",
                    task_name,
                    source,
                    task_backend,
                    backend,
                    backend,
                )
