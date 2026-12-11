"""Static task catalog generation for calibration task sources.

Task metadata is read from source with the AST and never by importing task
modules, so listing tasks cannot run workflow code:

- ``expressions``: the restricted evaluator for constant and default expressions.
- ``constants``: module constant collection across confined imports.
- ``parameters``: parameter spec declarations.
- ``extraction``: ``TaskInfo`` records from one source file.
- ``discovery``: confined walk over a backend directory.
- ``catalog``: deterministic catalog generation.
- ``manifest``: the versioned catalog schema and the packaged built-in manifest.
- ``overlay``: layering of plugin and ``CALIB_TASKS_EXTRA_PATHS`` tasks over the base tasks.
- ``plugins``: static location of ``plugins.yaml`` and ``qdash.plugins`` task module sources.

``scripts/generate_task_catalog.py`` writes the catalog of ``src/qdash/workflow/calibtasks/``
and of the bundled plugin task packages (each manifest's ``bundled_task_module``, such as
``qdash_qubex.tasks``) to ``builtin_task_catalog.json`` in this package. ``TaskFileService`` serves the built-in
tasks from that manifest without reading the workflow sources, and parses sources with
``discover_tasks`` only for task directories an operator configures: ``CALIB_TASKS_PATH``
replaces the built-in tasks, the plugin task modules of a backend are overlaid on them, and
each ``CALIB_TASKS_EXTRA_PATHS`` directory is overlaid on the result.
"""

from qdash.api.lib.task_catalog.catalog import (
    TaskCatalogError,
    build_task_catalog,
    render_task_catalog,
)
from qdash.api.lib.task_catalog.constants import ConstantCollector, default_import_roots
from qdash.api.lib.task_catalog.discovery import (
    TaskDiscovery,
    discover_tasks,
    is_extension_task_entry,
    iter_python_files,
    task_constant_collector,
)
from qdash.api.lib.task_catalog.expressions import (
    UnsupportedExpressionError,
    evaluate_expression,
)
from qdash.api.lib.task_catalog.extraction import SourceExtraction, extract_tasks_from_source
from qdash.api.lib.task_catalog.manifest import (
    BUILTIN_TASK_CATALOG_PATH,
    TASK_CATALOG_FILENAME,
    TASK_CATALOG_VERSION,
    TaskCatalog,
    TaskCatalogFormatError,
    load_builtin_task_catalog,
    parse_task_catalog,
)
from qdash.api.lib.task_catalog.overlay import (
    borrow_overlay_tasks,
    merge_overlay_layers,
    overlay_tasks,
)
from qdash.api.lib.task_catalog.parameters import (
    RABI_NORMALIZATION_INPUT_UNITS,
    extract_parameter_metadata,
    extract_run_parameters,
)
from qdash.api.lib.task_catalog.plugins import (
    PluginTaskSource,
    bundled_task_directories,
    bundled_task_modules,
    plugin_backends,
    plugin_task_sources,
    resolve_module_source,
    task_inheritance,
)

__all__ = [
    "BUILTIN_TASK_CATALOG_PATH",
    "RABI_NORMALIZATION_INPUT_UNITS",
    "TASK_CATALOG_FILENAME",
    "TASK_CATALOG_VERSION",
    "ConstantCollector",
    "PluginTaskSource",
    "SourceExtraction",
    "TaskCatalog",
    "TaskCatalogError",
    "TaskCatalogFormatError",
    "TaskDiscovery",
    "UnsupportedExpressionError",
    "borrow_overlay_tasks",
    "build_task_catalog",
    "bundled_task_directories",
    "bundled_task_modules",
    "default_import_roots",
    "discover_tasks",
    "evaluate_expression",
    "extract_parameter_metadata",
    "extract_run_parameters",
    "extract_tasks_from_source",
    "is_extension_task_entry",
    "iter_python_files",
    "load_builtin_task_catalog",
    "merge_overlay_layers",
    "overlay_tasks",
    "parse_task_catalog",
    "plugin_backends",
    "plugin_task_sources",
    "render_task_catalog",
    "resolve_module_source",
    "task_constant_collector",
    "task_inheritance",
]
