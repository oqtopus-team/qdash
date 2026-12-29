"""Import custom calibration task modules from directories outside the plugins.

``CALIB_TASKS_EXTRA_PATHS`` lists directories, separated by ``os.pathsep``, that hold
``<root>/<backend>/**/<module>.py``. ``ensure_backend_tasks_loaded`` in
``calibtasks/loader.py`` imports the directories of one backend with
:func:`import_custom_modules` and layers the tasks the modules define over the plugin tasks, so
a process never imports the directories of a backend it does not run.

Import rules:

- Roots come in the listed order, and the modules of a backend directory in the order of
  their relative path components, as the API catalog parses them. The last definition of a
  task name wins.
- A root that does not exist is skipped with an info log.
- Each root is imported as its own synthetic package named ``_qdash_calibtasks_ext_<hash>``,
  derived from the resolved root path. Custom modules therefore never collide with another
  module or root, and a module can import its siblings with relative imports. Directories
  need no ``__init__.py``.
- Hidden entries, ``__pycache__``, and names that start with ``_`` are not imported
  directly; a task module may still import its private helpers. Names that are not valid
  Python identifiers are skipped with a warning.
- A module that fails to import is logged with its traceback and left out, and the import
  continues with the next module. It is not retried in this process.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.common.config.path_resolver import (
    is_extension_module_name,
    resolve_extra_calibtasks_paths,
)
from qdash.plugin_sdk.module_state import module_state_restored_on_error
from qdash.plugin_sdk.task_discovery import source_order

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

logger = logging.getLogger(__name__)

EXTENSION_PACKAGE_PREFIX: Final = "_qdash_calibtasks_ext_"

# Modules that raised on import; never retried in this process.
_failed_modules: set[str] = set()


@dataclass(frozen=True)
class CustomTaskModule:
    """An imported custom task module: its name in ``sys.modules`` and its file."""

    name: str
    path: Path


def extension_package_name(root: Path) -> str:
    """Return the synthetic package name under which ``root`` is imported."""
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return f"{EXTENSION_PACKAGE_PREFIX}{digest}"


def import_custom_modules(
    backend: str, plugin_modules: Collection[str] = ()
) -> tuple[list[CustomTaskModule], set[str]]:
    """Import the custom task modules of ``backend``.

    A module imported before, such as by a sibling, is returned from the import cache, and one
    that fails to import is logged and left out. What it changed in another custom module or in
    ``plugin_modules`` before it raised is undone. The caller holds the task loader's lock.

    Returns:
        The imported modules in load order, and the names of those that failed in this process.
    """
    modules: list[CustomTaskModule] = []
    roots = resolve_extra_calibtasks_paths()
    scope = [*map(extension_package_name, roots), *plugin_modules]
    for root in roots:
        if not root.is_dir():
            logger.info("Custom calibration task directory %s does not exist; skipping", root)
            continue
        package = _ensure_root_package(root)
        modules.extend(
            module
            for module in _iter_task_modules(root, package, backend)
            if _import(module, scope)
        )
    return modules, set(_failed_modules)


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


def _iter_task_modules(root: Path, package: str, backend: str) -> Iterator[CustomTaskModule]:
    """Yield the task modules under ``<root>/<backend>`` in the API catalog's order."""
    backend_dir = root / backend
    if not backend_dir.is_dir() or not _is_public_entry(backend, backend_dir):
        return
    sources: list[tuple[str, ...]] = []
    for directory, dirnames, filenames in os.walk(backend_dir):
        current = Path(directory)
        dirnames[:] = [name for name in dirnames if _is_public_entry(name, current / name)]
        relative = current.relative_to(backend_dir).parts
        for filename in filenames:
            source = current / filename
            if source.suffix == ".py" and _is_public_entry(source.stem, source):
                sources.append((*relative, filename))
    for parts in sorted(sources, key=source_order):
        path = backend_dir.joinpath(*parts)
        yield CustomTaskModule(".".join((package, backend, *parts[:-1], path.stem)), path)


def _import(module: CustomTaskModule, scope: Collection[str]) -> bool:
    """Import ``module`` and return whether it can be used, logging the first failure."""
    if module.name in _failed_modules:
        return False
    try:
        # Undoes what the module changed in the task modules before it raised, and forgets the
        # ones it pulled in, which are imported again on their own turn.
        with module_state_restored_on_error(scope):
            importlib.import_module(module.name)
    except Exception:
        logger.exception("Failed to load custom calibration task module %s", module.path)
        _failed_modules.add(module.name)
        return False
    return True
