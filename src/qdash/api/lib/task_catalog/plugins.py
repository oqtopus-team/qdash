"""Locate the sources of plugin task modules without importing them.

The workflow loader imports the ``task_modules`` of the backend's ``qdash.plugins``
``BackendSpec``, then the ``task_modules`` the backend's ``plugins.yaml`` entry lists,
then the ``modules`` of other plugins' ``TaskSpec`` entries for the backend, and
registers the tasks they define (see ``qdash.workflow.calibtasks.loader``). The catalog lists
the same tasks by parsing those modules' sources, so it must find the files without running
any plugin code.

A plugin that ships a generated task catalog names its task package in its manifest's
``bundled_task_module`` (see ``bundled_task_modules``). ``scripts/generate_task_catalog.py``
parses those packages into the plugins' catalogs, so they are not parsed again here.

``importlib.util.find_spec("pkg.tasks")`` would import ``pkg``, so only the top-level name
goes through ``find_spec``, which consults the import finders without executing a module.
The rest of a dotted name is resolved on the file system from the top-level package's
search locations, as the path finder does: a regular package (a directory with
``__init__.py``) wins over a ``.py`` module, which wins over a namespace directory. A
package is parsed whole, including its ``__init__.py`` files; a module is parsed alone.

A plugin may instead describe a backend's tasks with a declared catalog,
``BackendSpec.task_catalog`` or ``TaskSpec.catalog``, for tasks built from functions or
generated at run time, which source parsing cannot see. A declared catalog takes the place of
the spec's own modules in the load order, which are then not parsed (see ``declared``).

A malformed ``plugins.yaml`` module name, a plugin that cannot be loaded, or a module whose
source cannot be found is logged and skipped, so one broken plugin does not hide the other tasks.
"""

from __future__ import annotations

import importlib.util
import keyword
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.api.lib.backend_manifest import list_registered_backend_manifests
from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
from qdash.api.lib.task_catalog.discovery import is_task_entry
from qdash.common.config.plugins import BackendDefinition, load_plugins_config
from qdash.common.plugins import iter_backend_specs, iter_task_specs

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.plugin_sdk import BackendSpec, PluginSpec, TaskSpec

logger = logging.getLogger(__name__)

TASK_MODULE_SOURCE: Final = "task module"
"""Source label of a ``plugins.yaml`` ``task_modules`` entry."""
PLUGIN_TASK_MODULE_SOURCE: Final = "qdash.plugins task module"
"""Source label of a ``BackendSpec.task_modules`` entry."""
TASK_SPEC_SOURCE: Final = "qdash.plugins task spec"
"""Source label of a ``TaskSpec.modules`` entry."""
TASK_CATALOG_SOURCE: Final = "qdash.plugins task catalog"
"""Source label of a ``BackendSpec.task_catalog``."""
TASK_SPEC_CATALOG_SOURCE: Final = "qdash.plugins task spec catalog"
"""Source label of a ``TaskSpec.catalog``."""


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


@dataclass(frozen=True)
class PluginTaskCatalog:
    """A catalog a plugin declares for the tasks it adds to ``backend``.

    ``target`` is the ``"<module>:<attribute>"`` reference the spec names; it is resolved by
    ``declared.declared_catalog_tasks`` only when the tasks are listed.
    """

    backend: str
    target: str
    source: str


PluginTaskLayer = PluginTaskSource | PluginTaskCatalog
"""One plugin layer of a backend's tasks: parsed module sources or a declared catalog."""


def is_dotted_module_name(name: object) -> bool:
    """Return whether ``name`` is a dotted Python module path such as ``my_lab.tasks``."""
    return isinstance(name, str) and all(
        part.isidentifier() and not keyword.iskeyword(part) for part in name.split(".")
    )


def plugin_task_layers(backend: str) -> list[PluginTaskLayer]:
    """Return the plugin task layers of ``backend`` in the workflow's load order.

    The backend's own tasks come first: the declared catalog of the plugin that provides
    ``backend``, or else its ``task_modules``. Then come the configured ``task_modules`` in
    the listed order, then each other plugin's ``TaskSpec``, in plugin id order, as its
    declared catalog or else its modules. A module whose source cannot be found is left out,
    and a bundled task package is served from its plugin's catalog and is never listed.
    """
    layers: list[PluginTaskLayer] = []
    for kind, value, origin in _declared_layers(backend):
        if kind == "catalog":
            layers.append(PluginTaskCatalog(backend, value, origin))
            continue
        resolved = resolve_module_source(value)
        if not resolved:
            logger.warning(
                "Backend %r %s %r has no Python source the task catalog can read; "
                "its tasks are not listed",
                backend,
                origin,
                value,
            )
        layers.extend(
            PluginTaskSource(backend, value, origin, directory, module_file)
            for directory, module_file in resolved
        )
    return layers


def plugin_task_sources(backend: str) -> list[PluginTaskSource]:
    """Return the resolvable plugin task sources of ``backend`` in the workflow's load order.

    These are the parsed layers of ``plugin_task_layers``, without the declared catalogs.
    """
    return [layer for layer in plugin_task_layers(backend) if isinstance(layer, PluginTaskSource)]


def plugin_backends() -> set[str]:
    """Return the backends with a resolvable plugin task source or a loadable declared catalog."""
    candidates = {
        name for name, definition in _backend_definitions().items() if definition.task_modules
    }
    backend_specs, task_specs = _plugin_specs()
    candidates.update(
        spec.name for _, spec in backend_specs if spec.task_modules or spec.task_catalog is not None
    )
    candidates.update(spec.backend for _, spec in task_specs)
    return {backend for backend in candidates if _has_listable_layer(backend)}


def _has_listable_layer(backend: str) -> bool:
    return any(
        isinstance(layer, PluginTaskSource) or declared_catalog_tasks(layer) is not None
        for layer in plugin_task_layers(backend)
    )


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


def bundled_task_modules() -> dict[str, str]:
    """Return the bundled task package of each backend manifest that declares one.

    The plugins' bundled catalogs already list these packages' tasks, so ``plugin_task_sources``
    skips them, and ``bundled_task_directories`` locates them for the catalog generator. A
    manifest whose ``bundled_task_module`` is not a dotted module name is logged and skipped,
    and manifests that cannot be loaded leave nothing bundled.
    """
    try:
        manifests = list_registered_backend_manifests()
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Cannot load backend manifests to find bundled task modules: %s", exc)
        return {}
    modules: dict[str, str] = {}
    for name, manifest in manifests.items():
        module = manifest.bundled_task_module
        if module is None:
            continue
        if not is_dotted_module_name(module):
            logger.warning(
                "Skipping backend %r bundled task module %r: it must name a Python module",
                name,
                module,
            )
            continue
        modules[name] = module
    return modules


def task_inheritance() -> dict[str, str]:
    """Return the backend each backend manifest inherits its unimplemented tasks from.

    Maps a backend to its manifest's ``inherits_tasks_from``. Manifests that cannot be
    loaded leave nothing inherited.
    """
    try:
        manifests = list_registered_backend_manifests()
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Cannot load backend manifests to find task inheritance: %s", exc)
        return {}
    return {
        name: manifest.inherits_tasks_from
        for name, manifest in manifests.items()
        if manifest.inherits_tasks_from is not None
    }


def bundled_task_directories() -> dict[str, Path]:
    """Return the package directory of each bundled task module that can be located.

    The packages are found as ``resolve_module_source`` finds plugin sources, without
    importing them. A package that is not installed is left out.
    """
    directories: dict[str, Path] = {}
    for backend, module in bundled_task_modules().items():
        resolved = resolve_module_source(module)
        if len(resolved) == 1 and resolved[0][1] is None:
            directories[backend] = resolved[0][0]
    return directories


def _plugin_specs() -> tuple[
    tuple[tuple[PluginSpec, BackendSpec], ...], tuple[tuple[PluginSpec, TaskSpec], ...]
]:
    """Return the ``qdash.plugins`` backend and task specs, each in plugin id order.

    Plugins that cannot be loaded are logged and leave nothing, so one broken plugin does
    not hide the other tasks.
    """
    try:
        return iter_backend_specs(), iter_task_specs()
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Cannot load qdash.plugins plugins to find their task modules: %s", exc)
        return (), ()


def _declared_layers(backend: str) -> Iterator[tuple[str, str, str]]:
    """Yield ``(kind, value, source)`` for each plugin task layer of ``backend``, in order.

    ``kind`` is ``"module"`` for a module path or ``"catalog"`` for a declared catalog
    reference. The bundled task module is left out, each module is yielded once, and a
    ``TaskSpec`` module that is also one of the backend's own is left to the backend, as
    the worker loads it.
    """
    backend_specs, task_specs = _plugin_specs()
    bundled = bundled_task_modules().get(backend)
    own_specs = [spec for _, spec in backend_specs if spec.name == backend]
    own_modules = [module for spec in own_specs for module in spec.task_modules]
    own_catalogs = [spec.task_catalog for spec in own_specs if spec.task_catalog is not None]
    for catalog in own_catalogs:
        yield "catalog", catalog, TASK_CATALOG_SOURCE
    if not own_catalogs:
        for module in dict.fromkeys(own_modules):
            if module != bundled:
                yield "module", module, PLUGIN_TASK_MODULE_SOURCE
    definition = _backend_definitions().get(backend)
    for module in definition.task_modules if definition is not None else []:
        if is_dotted_module_name(module):
            yield "module", module, TASK_MODULE_SOURCE
        else:
            logger.warning("Skipping malformed backend %r task module %r", backend, module)
    seen = {*own_modules, bundled}
    for _, task_spec in task_specs:
        if task_spec.backend != backend:
            continue
        if task_spec.catalog is not None:
            yield "catalog", task_spec.catalog, TASK_SPEC_CATALOG_SOURCE
            continue
        for module in task_spec.modules:
            if module not in seen:
                seen.add(module)
                yield "module", module, TASK_SPEC_SOURCE


def _backend_definitions() -> dict[str, BackendDefinition]:
    try:
        return load_plugins_config().backends
    except ValueError as exc:
        logger.warning("Cannot read plugin task modules from plugins.yaml: %s", exc)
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
