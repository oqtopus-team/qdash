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

``scripts/generate_task_catalog.py`` writes the catalog of ``src/qdash/workflow/calibtasks/``
to ``builtin_task_catalog.json`` in this package. ``TaskFileService`` serves the built-in
tasks from that manifest without reading the workflow sources, and parses sources with
``discover_tasks`` only for a task directory an operator configures with ``CALIB_TASKS_PATH``.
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
from qdash.api.lib.task_catalog.parameters import (
    RABI_NORMALIZATION_INPUT_UNITS,
    extract_parameter_metadata,
    extract_run_parameters,
)

__all__ = [
    "BUILTIN_TASK_CATALOG_PATH",
    "RABI_NORMALIZATION_INPUT_UNITS",
    "TASK_CATALOG_FILENAME",
    "TASK_CATALOG_VERSION",
    "ConstantCollector",
    "SourceExtraction",
    "TaskCatalog",
    "TaskCatalogError",
    "TaskCatalogFormatError",
    "TaskDiscovery",
    "UnsupportedExpressionError",
    "build_task_catalog",
    "default_import_roots",
    "discover_tasks",
    "evaluate_expression",
    "extract_parameter_metadata",
    "extract_run_parameters",
    "extract_tasks_from_source",
    "iter_python_files",
    "load_builtin_task_catalog",
    "parse_task_catalog",
    "render_task_catalog",
    "task_constant_collector",
]
