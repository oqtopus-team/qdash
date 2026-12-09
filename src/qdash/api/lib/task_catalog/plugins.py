"""Locate the sources of plugin task modules without importing them.

The workflow loader imports the ``task_modules`` a backend's ``backend.yaml`` entry lists,
then the ``qdash.calibtasks`` entry points named after the backend, and registers the tasks
they define (see ``qdash.workflow.calibtasks.loader``). The catalog lists the same tasks by
parsing those modules' sources, so it must find the files without running any plugin code.

``importlib.util.find_spec("pkg.tasks")`` would import ``pkg``, so only the top-level name
goes through ``find_spec``, which consults the import finders without executing a module.
The rest of a dotted name is resolved on the file system from the top-level package's
search locations, as the path finder does: a regular package (a directory with
``__init__.py``) wins over a ``.py`` module, which wins over a namespace directory. A
package is parsed whole, including its ``__init__.py`` files; a module is parsed alone.

A malformed name, an entry point that names an attribute, or a module whose source cannot
be found is logged and skipped, so one broken plugin does not hide the other tasks.
"""

from __future__ import annotations

import importlib.util
import keyword
import logging
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.api.lib.task_catalog.discovery import is_task_entry
from qdash.common.config.backend import BackendDefinition, load_backend_config

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP: Final = "qdash.calibtasks"
TASK_MODULE_SOURCE: Final = "task module"
ENTRY_POINT_SOURCE: Final = f"{ENTRY_POINT_GROUP} entry point"


@dataclass(frozen=True)
class PluginTaskSource:
    """The source tree of one plugin task module.

    ``directory`` is the package directory, or the directory holding the module file
    ``module_file``. It is also the trusted root the files are read from.
    """

    backend: str
    module: str
    source: str
    directory: Path
    module_file: str | None = None

    @property
    def is_package(self) -> bool:
        """Whether the module is a package, parsed with every file under it."""
        return self.module_file is None

    def include(self, name: str, is_dir: bool) -> bool:
        """Return whether a walked entry belongs to this module's sources."""
        if self.module_file is not None:
            return not is_dir and name == self.module_file
        return is_task_entry(name, is_dir)


def is_dotted_module_name(name: object) -> bool:
    """Return whether ``name`` is a dotted Python module path such as ``my_lab.tasks``."""
    return isinstance(name, str) and all(
        part.isidentifier() and not keyword.iskeyword(part) for part in name.split(".")
    )


def plugin_task_sources(backend: str) -> list[PluginTaskSource]:
    """Return the resolvable plugin task sources of ``backend`` in the workflow's load order.

    The configured ``task_modules`` come first, in the listed order, then the
    ``qdash.calibtasks`` entry points named ``backend``.
    """
    sources: list[PluginTaskSource] = []
    for module, origin in _declared_modules(backend):
        resolved = resolve_module_source(module)
        if not resolved:
            logger.warning(
                "Backend %r %s %r has no Python source the task catalog can read; "
                "its tasks are not listed",
                backend,
                origin,
                module,
            )
        sources.extend(
            PluginTaskSource(backend, module, origin, directory, module_file)
            for directory, module_file in resolved
        )
    return sources


def plugin_backends() -> set[str]:
    """Return the backends that have at least one resolvable plugin task source."""
    candidates = {
        name for name, definition in _backend_definitions().items() if definition.task_modules
    }
    candidates.update(entry_point.name for entry_point in entry_points(group=ENTRY_POINT_GROUP))
    return {backend for backend in candidates if plugin_task_sources(backend)}


def resolve_module_source(module: str) -> list[tuple[Path, str | None]]:
    """Return where the source of ``module`` lives, or an empty list if it has none.

    Each item is a package directory with None, or the directory and file name of a plain
    module. A namespace package may span several directories. Only the top-level package is
    looked up through ``importlib.util.find_spec``, which imports nothing; the rest of the
    name is resolved on the file system. A compiled or frozen module has no source to list.
    """
    top_level, *rest = module.split(".")
    try:
        spec = importlib.util.find_spec(top_level)
    except (ImportError, ValueError) as exc:
        logger.warning("Cannot locate plugin task package %r: %s", top_level, exc)
        return []
    if spec is None:
        return []
    if spec.submodule_search_locations is None:
        # A plain module has no submodules.
        return [] if rest else _module_file(spec.origin)
    locations = [Path(location) for location in spec.submodule_search_locations]
    for depth, part in enumerate(rest):
        child = _find_child(locations, part)
        if child is None:
            return []
        if isinstance(child, tuple):
            return [child] if depth == len(rest) - 1 else []
        locations = child
    return [(location, None) for location in locations]


def _declared_modules(backend: str) -> Iterator[tuple[str, str]]:
    definition = _backend_definitions().get(backend)
    for module in definition.task_modules if definition is not None else []:
        if is_dotted_module_name(module):
            yield module, TASK_MODULE_SOURCE
        else:
            logger.warning("Skipping malformed backend %r task module %r", backend, module)
    for entry_point in entry_points(group=ENTRY_POINT_GROUP, name=backend):
        # EntryPoint.module and .attr raise on a value that does not match the entry point
        # syntax, so read the value itself; an attribute (":") fails the dotted-name check.
        module = entry_point.value.partition("[")[0].strip()
        if not is_dotted_module_name(module):
            logger.warning(
                "Skipping backend %r %s %r: it must name a Python module",
                backend,
                ENTRY_POINT_SOURCE,
                entry_point.value,
            )
            continue
        yield module, ENTRY_POINT_SOURCE


def _backend_definitions() -> dict[str, BackendDefinition]:
    try:
        return load_backend_config().backends
    except ValueError as exc:
        logger.warning("Cannot read plugin task modules from backend.yaml: %s", exc)
        return {}


def _module_file(origin: str | None) -> list[tuple[Path, str | None]]:
    if origin is None or not origin.endswith(".py"):
        return []
    path = Path(origin)
    return [(path.parent, path.name)] if path.is_file() else []


def _find_child(locations: list[Path], part: str) -> list[Path] | tuple[Path, str | None] | None:
    """Resolve submodule ``part`` across a package's search locations, as the path finder does.

    Returns the search locations of a package, the directory and file name of a module, or
    None when no location holds ``part``.
    """
    portions: list[Path] = []
    for location in locations:
        directory = location / part
        if (directory / "__init__.py").is_file():
            return [directory]
        if (location / f"{part}.py").is_file():
            return location, f"{part}.py"
        if directory.is_dir():
            portions.append(directory)
    return portions or None
