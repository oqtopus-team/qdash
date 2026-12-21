"""Static task catalog generation for calibration task sources.

Task metadata is read from source with the AST and never by importing task
modules, so listing tasks cannot run workflow code:

- ``expressions``: the restricted evaluator for constant and default expressions.
- ``constants``: module constant collection across confined imports.
- ``parameters``: parameter spec declarations.
- ``extraction``: ``TaskInfo`` records from one source file.
- ``discovery``: confined walk over a backend directory.
- ``catalog``: deterministic catalog generation.
- ``manifest``: the versioned catalog schema and the catalogs plugins ship.
- ``overlay``: layering of plugin and ``CALIB_TASKS_EXTRA_PATHS`` tasks over the base tasks.
- ``plugins``: static location of ``plugins.yaml`` and ``qdash.plugins`` task module sources.
- ``user_tasks``: checks of a project-defined task's source and its catalog entry.
- ``declared``: the catalogs plugins declare for tasks that source parsing cannot see, such as
  tasks built from functions; resolving one imports plugin code, so it is the one exception
  to the rule above.

``scripts/generate_task_catalog.py`` writes the catalog of each bundled plugin task package
(each manifest's ``bundled_task_module``, such as ``qdash_qubex.tasks``) to the file the
manifest's ``bundled_task_catalog_resolver`` returns, inside the plugin. ``TaskFileService``
serves those built-in tasks from the plugins' catalogs without reading the task sources, and
parses sources with ``discover_tasks`` only for task directories an operator configures:
``CALIB_TASKS_PATH`` replaces the built-in tasks, the plugin task modules of a backend are
overlaid on them, and each ``CALIB_TASKS_EXTRA_PATHS`` directory is overlaid on the result.
"""

from qdash.api.lib.task_catalog.catalog import (
    TaskCatalogError,
    build_task_catalog,
    render_task_catalog,
)
from qdash.api.lib.task_catalog.constants import ConstantCollector, default_import_roots
from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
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
    TASK_CATALOG_FILENAME,
    TASK_CATALOG_VERSION,
    TaskCatalog,
    TaskCatalogFormatError,
    bundled_task_catalog_paths,
    load_bundled_task_catalog,
    parse_task_catalog,
    read_task_catalog,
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
    PluginTaskCatalog,
    PluginTaskLayer,
    PluginTaskSource,
    bundled_task_directories,
    bundled_task_modules,
    plugin_backends,
    plugin_task_layers,
    plugin_task_sources,
    resolve_module_source,
    task_inheritance,
)
from qdash.api.lib.task_catalog.user_tasks import (
    MAX_USER_TASK_NAME_LENGTH,
    SourceProblem,
    UserTaskAnalysis,
    analyze_user_task_source,
    is_valid_user_task_name,
    user_task_file_path,
)

__all__ = [
    "MAX_USER_TASK_NAME_LENGTH",
    "RABI_NORMALIZATION_INPUT_UNITS",
    "TASK_CATALOG_FILENAME",
    "TASK_CATALOG_VERSION",
    "ConstantCollector",
    "PluginTaskCatalog",
    "PluginTaskLayer",
    "PluginTaskSource",
    "SourceExtraction",
    "SourceProblem",
    "TaskCatalog",
    "TaskCatalogError",
    "TaskCatalogFormatError",
    "TaskDiscovery",
    "UnsupportedExpressionError",
    "UserTaskAnalysis",
    "analyze_user_task_source",
    "borrow_overlay_tasks",
    "build_task_catalog",
    "bundled_task_catalog_paths",
    "bundled_task_directories",
    "bundled_task_modules",
    "clear_declared_catalog_cache",
    "declared_catalog_tasks",
    "default_import_roots",
    "discover_tasks",
    "evaluate_expression",
    "extract_parameter_metadata",
    "extract_run_parameters",
    "extract_tasks_from_source",
    "is_extension_task_entry",
    "is_valid_user_task_name",
    "iter_python_files",
    "load_bundled_task_catalog",
    "merge_overlay_layers",
    "overlay_tasks",
    "parse_task_catalog",
    "plugin_backends",
    "plugin_task_layers",
    "plugin_task_sources",
    "read_task_catalog",
    "render_task_catalog",
    "resolve_module_source",
    "task_constant_collector",
    "task_inheritance",
    "user_task_file_path",
]
