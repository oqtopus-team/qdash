"""Load the built-in task catalog manifest packaged with the API.

``builtin_task_catalog.json`` is generated from ``src/qdash/workflow/calibtasks/`` by
``scripts/generate_task_catalog.py`` and checked in next to this module. The API serves the
built-in tasks from it, so it needs neither the workflow task sources on disk nor the AST
parser at runtime. This module imports nothing from the source parser.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Final, TypedDict

TASK_CATALOG_FILENAME: Final = "task_catalog.json"
TASK_CATALOG_VERSION: Final = 1
BUILTIN_TASK_CATALOG_PATH: Final = Path(__file__).with_name("builtin_task_catalog.json")


class TaskCatalog(TypedDict):
    """Schema of a task catalog document."""

    version: int
    backends: dict[str, list[dict[str, object]]]


class TaskCatalogFormatError(ValueError):
    """A catalog document does not have the supported schema version or shape."""


def parse_task_catalog(document: object) -> TaskCatalog:
    """Return ``document`` as a catalog after checking its version and shape.

    Raises
    ------
    TaskCatalogFormatError
        If ``document`` is not a version ``TASK_CATALOG_VERSION`` catalog whose
        ``backends`` map names to lists of task objects.

    """
    if not isinstance(document, dict):
        raise TaskCatalogFormatError("catalog is not a JSON object")
    version = document.get("version")
    if version != TASK_CATALOG_VERSION:
        raise TaskCatalogFormatError(f"unsupported catalog version {version!r}")
    backends = document.get("backends")
    if not isinstance(backends, dict) or not all(
        isinstance(name, str)
        and isinstance(tasks, list)
        and all(isinstance(task, dict) for task in tasks)
        for name, tasks in backends.items()
    ):
        raise TaskCatalogFormatError("catalog backends must map names to lists of task objects")
    return {"version": version, "backends": backends}


@lru_cache(maxsize=1)
def load_builtin_task_catalog() -> TaskCatalog:
    """Return the packaged built-in catalog, read once per process.

    Raises
    ------
    OSError
        If the manifest is missing from the installed package.
    TaskCatalogFormatError
        If the manifest is not valid JSON or not a supported catalog.

    """
    try:
        document = json.loads(BUILTIN_TASK_CATALOG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TaskCatalogFormatError(f"{BUILTIN_TASK_CATALOG_PATH} is not valid JSON") from exc
    return parse_task_catalog(document)
