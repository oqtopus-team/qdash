"""Static task catalog generation for calibration task sources.

Task metadata is read from source with the AST and never by importing task
modules, so listing tasks cannot run workflow code:

- ``expressions``: the restricted evaluator for constant and default expressions.
- ``constants``: module constant collection across confined imports.
- ``parameters``: parameter spec declarations.
- ``extraction``: ``TaskInfo`` records from one source file.
- ``discovery``: confined walk over a backend directory.
- ``catalog``: deterministic ``task_catalog.json`` generation.

``scripts/generate_task_catalog.py`` publishes the catalog, and ``TaskFileService``
loads it at runtime, using ``discover_tasks`` only as a fallback.
"""

from qdash.api.lib.task_catalog.catalog import (
    TASK_CATALOG_FILENAME,
    TASK_CATALOG_VERSION,
    TaskCatalog,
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
from qdash.api.lib.task_catalog.parameters import (
    RABI_NORMALIZATION_INPUT_UNITS,
    extract_parameter_metadata,
    extract_run_parameters,
)

__all__ = [
    "RABI_NORMALIZATION_INPUT_UNITS",
    "TASK_CATALOG_FILENAME",
    "TASK_CATALOG_VERSION",
    "ConstantCollector",
    "SourceExtraction",
    "TaskCatalog",
    "TaskCatalogError",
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
    "render_task_catalog",
    "task_constant_collector",
]
