"""Find the task classes a loaded task module contributes to a backend.

Defining a ``BaseTask`` subclass registers it nowhere. The QDash worker and the conformance
kit import a task module a plugin declares and then call :func:`find_module_tasks`, so both agree
on its tasks, and an import elsewhere in the process adds none. The rule is:

- A package whose ``ALL_TASKS`` is a list or tuple of its task classes contributes exactly
  those. A task its loaded modules define but ``ALL_TASKS`` leaves out is logged, because the
  source-parsing task catalog lists it.
- Any other module contributes the named ``BaseTask`` subclasses its attributes hold, directly
  or in a list, tuple, or dict. A package also contributes those of all its submodules, which
  are imported for it, in the order :func:`source_order` gives; the later of two modules wins
  a name. The source-parsing task catalog reads the same files. Which submodules the process
  imported before makes no difference: one that the package's importer cannot list, such as a
  custom importer without ``iter_modules``, takes part only through the classes that the other
  modules hold.
- A submodule that fails to import is logged and contributes nothing, not even a class it added
  to another module or task source. A package that needs it imports it itself, which fails the package.
- A class imported from a module no task source covers counts for the importing module, but a
  class the importing source defines itself wins. A class another task source contributes is
  left to that source.
- In one module, or one ``ALL_TASKS``, a subclass replaces the task it extends when both have
  the same name. Two unrelated classes with one name are ambiguous and raise ``ValueError``.

This module is internal to QDash and not part of the plugin contract.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Final

from typing_extensions import TypeIs

from qdash.plugin_sdk.module_state import is_within, module_state_restored_on_error
from qdash.plugin_sdk.task import BaseTask, _check_task_identity

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

logger = logging.getLogger(__name__)

TASK_COLLECTION: Final = "ALL_TASKS"
"""The attribute in which a task package enumerates its tasks."""

_PACKAGE_INIT: Final = "__init__.py"

TaskClass = type[BaseTask]
_TaskKey = tuple[str, str]


def source_order(parts: Sequence[str]) -> tuple[tuple[int, str], ...]:
    """Return the sort key of a task source file, given its path components below its root.

    Files sort by path, and a package's ``__init__.py`` after everything else in its
    directory. The last definition of a task name wins, in the worker and in the API catalog.
    """
    *directories, filename = parts
    last = (1, "") if filename == _PACKAGE_INIT else (0, filename)
    return (*((0, directory) for directory in directories), last)


def import_task_submodules(sources: Collection[str], scope: Collection[str]) -> set[str]:
    """Import the submodules of the imported task modules ``sources`` that enumerate no tasks.

    A caller with several sources calls this before :func:`find_module_tasks`, so a submodule
    that fails is known before the tasks of any source are read.

    Args:
        sources: The task modules of one backend.
        scope: Every task module whose state a failing submodule must leave unchanged.

    Returns:
        The names of the submodules that failed.
    """
    failed: set[str] = set()
    for source in sources:
        if _enumerated_tasks(sys.modules[source], [s for s in sources if s != source]) is None:
            _import_submodules(source, scope, failed)
    return failed


def find_module_tasks(
    module_name: str,
    backend: str,
    *,
    other_sources: Collection[str] = (),
    failed_modules: Collection[str] = (),
) -> list[TaskClass]:
    """Return the task classes the imported module ``module_name`` contributes.

    Args:
        module_name: A task module of ``backend`` that is already in ``sys.modules``.
        backend: The backend the module is loaded for. A task the module defines for another
            backend is returned too; one it merely imports is not.
        other_sources: The other task modules of ``backend``, whose tasks are left to them.
        failed_modules: The modules that failed to import for ``backend``. They are not imported
            again, and a class they define does not count wherever it is held.

    Raises:
        ValueError: Two unrelated classes of one module, or of one ``ALL_TASKS``, share a
            backend and name, or a task's name or backend is not a string.
    """
    root = sys.modules[module_name]
    listed = _enumerated_tasks(root, other_sources)
    failed = set(failed_modules)
    if listed is not None:
        listed = [task for task in listed if not _is_covered(task, failed)]
        enumerated = _unambiguous(listed, f"{module_name}.{TASK_COLLECTION}")
        _report_omitted_tasks(module_name, backend, {name for _, name in enumerated})
        return list(enumerated.values())
    modules = _import_submodules(module_name, other_sources, failed)
    _report_unlisted_submodules(module_name, modules.keys() | failed)
    imported: dict[_TaskKey, TaskClass] = {}
    defined: dict[_TaskKey, TaskClass] = {}
    for module_path, module in modules.items():
        in_module: list[TaskClass] = []
        for task in _held_tasks(module):
            home = task.__module__
            if _is_covered(task, failed):
                continue
            if home == module.__name__ or not _is_held_at_home(task):
                in_module.append(task)
            elif (
                home not in modules
                and not _is_covered(task, other_sources)
                and (task.backend == backend or is_within(home, module_name))
            ):
                imported[_key(task)] = task
        defined.update(_unambiguous(in_module, f"Task module {module_path!r}"))
    return list({**imported, **defined}.values())


def _report_omitted_tasks(package: str, backend: str, listed: Collection[str]) -> None:
    """Log the tasks the loaded modules of ``package`` define but ``ALL_TASKS`` leaves out."""
    omitted = {
        str(task.name)
        for name, module in _loaded_submodules(package)
        for task in _held_tasks(module)
        if task.__module__ == name or not _is_held_at_home(task)
    }.difference(listed)
    if omitted:
        logger.warning(
            "%s.%s leaves out %s, which the package defines; backend %r does not load them",
            package,
            TASK_COLLECTION,
            ", ".join(sorted(omitted)),
            backend,
        )


def _report_unlisted_submodules(package: str, known: Collection[str]) -> None:
    """Log the loaded submodules that hold tasks but that the package's importer does not list."""
    for name, module in _loaded_submodules(package):
        if name not in known and _held_tasks(module):
            logger.warning(
                "Task package %s cannot list its submodule %s, so only the task classes other "
                "modules of the package hold take part; list the package's tasks in %s",
                package,
                name,
                TASK_COLLECTION,
            )


def _loaded_submodules(package: str) -> list[tuple[str, ModuleType]]:
    """Return ``package`` and its submodules in the import cache, for reports only.

    What the process imported so far must never decide which tasks a package contributes.
    """
    # An entry of ``sys.modules`` may be None or another object, whatever its annotation says.
    loaded: list[tuple[str, object]] = [*sys.modules.items()]
    return [
        (name, module)
        for name, module in loaded
        if is_within(name, package) and isinstance(module, ModuleType)
    ]


def _import_submodules(
    root: str, scope: Collection[str], failed: set[str]
) -> dict[str, ModuleType]:
    """Import every submodule below ``root`` that is not in ``failed``, and add those that fail.

    Returns ``root`` and the imported submodules by name, in :func:`source_order`.
    """
    modules = {root: sys.modules[root]}
    pending = [root]
    while pending:
        package = pending.pop(0)
        for child in _submodule_names(modules[package]):
            name = f"{package}.{child}"
            if name in failed:
                continue
            try:
                # Undoes what the submodule changed in the task modules before it raised, and
                # forgets the ones it pulled in, which are imported again on their own turn.
                with module_state_restored_on_error([root, *scope]):
                    modules[name] = importlib.import_module(name)
            except (Exception, SystemExit):
                logger.exception("Skipping submodule %s of task package %s", name, root)
                failed.add(name)
                continue
            pending.append(name)
    depth = root.count(".") + 1

    def order(name: str) -> tuple[tuple[int, str], ...]:
        parts = name.split(".")[depth:]
        if hasattr(modules[name], "__path__") or not parts:
            return source_order([*parts, _PACKAGE_INIT])
        return source_order([*parts[:-1], f"{parts[-1]}.py"])

    return {name: modules[name] for name in sorted(modules, key=order)}


def _submodule_names(package: ModuleType) -> list[str]:
    """Return the submodules of ``package`` on disk or in an archive, by name.

    A directory with Python files but no ``__init__.py`` is a namespace package.
    """
    locations = [str(location) for location in getattr(package, "__path__", ())]
    names = {info.name for info in pkgutil.iter_modules(locations)}
    for location in filter(Path.is_dir, map(Path, locations)):
        names.update(
            entry.name
            for entry in location.iterdir()
            if entry.is_dir() and next(entry.rglob("*.py"), None) is not None
        )
    return sorted(filter(is_submodule_name, names))


def is_submodule_name(name: str) -> bool:
    """Whether a submodule or directory ``name`` of a task package takes part.

    ``__main__`` does not, because importing it runs a program.
    """
    return name.isidentifier() and name not in {"__main__", "__pycache__"}


def _held_tasks(module: ModuleType) -> list[TaskClass]:
    """Return the named task classes the attributes of ``module`` hold, each once."""
    held: dict[TaskClass, None] = {}
    for value in list(vars(module).values()):
        candidates: Iterable[object] = (value,)
        if isinstance(value, dict):
            candidates = list(value.values())
        elif isinstance(value, (list, tuple)):
            candidates = value
        held.update((item, None) for item in candidates if _is_task_class(item) and item.name != "")
    return list(held)


def _is_task_class(value: object) -> TypeIs[TaskClass]:
    return isinstance(value, type) and issubclass(value, BaseTask)


def _is_held_at_home(task: TaskClass) -> bool:
    """Whether the module ``task`` names as its own holds it.

    It does not for a class a factory in another module built.
    """
    home = sys.modules.get(task.__module__)
    return home is not None and task in _held_tasks(home)


def _is_covered(task: TaskClass, sources: Iterable[str]) -> bool:
    return any(is_within(task.__module__, source) for source in sources)


def _enumerated_tasks(module: ModuleType, other_sources: Collection[str]) -> list[TaskClass] | None:
    """Return the tasks ``ALL_TASKS`` of a package enumerates, or ``None`` without one.

    A value that is not a list or tuple of task classes, or that holds tasks of another
    source, such as a collection imported from another package, enumerates nothing.
    """
    listed = vars(module).get(TASK_COLLECTION)
    if not hasattr(module, "__path__") or not isinstance(listed, (list, tuple)):
        return None
    if not all(_is_task_class(task) for task in listed):
        return None
    if any(_is_covered(task, other_sources) and _is_held_at_home(task) for task in listed):
        return None
    return [task for task in listed if task.name != ""]


def _key(task: TaskClass) -> _TaskKey:
    # The class was valid when it was created, but its attributes may have changed since.
    _check_task_identity(task)
    return task.backend, task.name


def _unambiguous(tasks: Iterable[TaskClass], owner: str) -> dict[_TaskKey, TaskClass]:
    """Key ``tasks`` by backend and name, keeping the most derived class of each name."""
    selected: dict[_TaskKey, TaskClass] = {}
    for task in tasks:
        current = selected.get(_key(task))
        if current is None or issubclass(task, current):
            selected[_key(task)] = task
            continue
        if issubclass(current, task):
            continue
        msg = (
            f"{owner} defines task {task.name!r} of backend {task.backend!r} more than once, as "
            f"{_describe(current)} and {_describe(task)}; give each task its own name"
        )
        raise ValueError(msg)
    return selected


def _describe(task: TaskClass) -> str:
    return f"{task.__module__}.{task.__qualname__}"
