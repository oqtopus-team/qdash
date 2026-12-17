"""Load the task catalogs plugins declare in ``BackendSpec.task_catalog`` and ``TaskSpec.catalog``.

A declared catalog describes the tasks of a plugin's task modules in place of parsing their
sources, so the catalog lists tasks built from functions or generated at run time. The spec
names it as ``"<module>:<attribute>"``, and the attribute is one of:

- the path of a ``task_catalog.json`` file, a ``str`` or ``os.PathLike``, relative to the
  directory of the module that defines it;
- a catalog document, ``{"version": 1, "backends": {<backend>: [<task>, ...]}}``;
- a sequence of tasks: ``qdash.plugin_sdk.TaskCatalogEntry`` records, task mappings, or
  ``BaseTask`` subclasses;
- a callable without arguments that returns one of the above.

Only the tasks of the spec's backend are taken from a document; a document may list other
backends, so one file can describe a plugin's tasks for several backends. Every task must
validate as a ``TaskInfo``; the runtime-only ``category`` and ``enabled`` fields are dropped.

Resolving a catalog imports plugin code, so it happens only when the API lists a backend's
tasks, never when plugins are discovered. Each catalog is resolved once per process. A
catalog that fails to import, raises, or is malformed is logged and skipped, so one broken
plugin does not hide the other plugins' tasks.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from qdash.api.lib.task_catalog.manifest import (
    RUNTIME_TASK_FIELDS,
    TaskCatalogFormatError,
    parse_task_catalog,
    read_task_catalog,
)
from qdash.api.schemas.task_file import TaskInfo
from qdash.common.plugins.errors import describe_error
from qdash.common.plugins.targets import import_target
from qdash.plugin_sdk import BaseTask, TaskCatalogEntry, task_catalog_entry_from_task

if TYPE_CHECKING:
    from qdash.api.lib.task_catalog.plugins import PluginTaskCatalog

logger = logging.getLogger(__name__)

_TaskRecord = dict[str, Any]


def declared_catalog_tasks(catalog: PluginTaskCatalog) -> list[TaskInfo] | None:
    """Return fresh ``TaskInfo`` records of ``catalog``'s backend, or ``None`` on failure.

    A failure is logged with the plugin source that declared the catalog.
    """
    try:
        records = _resolve(catalog.target, catalog.backend)
    except (OSError, TaskCatalogFormatError) as error:
        logger.warning(
            "Skipping the %s %r of backend %r: %s",
            catalog.source,
            catalog.target,
            catalog.backend,
            error,
        )
        return None
    except Exception as error:
        # The catalog is plugin code; any failure stays with that plugin. Its message may
        # quote plugin values, so only the error's type and origin are logged.
        logger.warning(
            "Skipping the %s %r of backend %r: %s",
            catalog.source,
            catalog.target,
            catalog.backend,
            describe_error(error),
        )
        return None
    return [TaskInfo.model_validate(record) for record in records]


def clear_declared_catalog_cache() -> None:
    """Forget the resolved catalogs, so the next listing resolves them again."""
    _resolve.cache_clear()
    read_task_catalog.cache_clear()


@lru_cache(maxsize=64)
def _resolve(target: str, backend: str) -> tuple[_TaskRecord, ...]:
    """Return the validated task records ``target`` declares for ``backend``.

    Raises:
        Exception: Importing or calling the target failed, or its value is malformed.
    """
    value = import_target(target)
    if callable(value) and not isinstance(value, type):
        value = value()
    if isinstance(value, (str, os.PathLike)):
        tasks = _document_tasks(read_task_catalog(_catalog_path(target, value)), backend)
    elif isinstance(value, Mapping):
        tasks = _document_tasks(parse_task_catalog(dict(value)), backend)
    elif isinstance(value, Sequence):
        tasks = [_task_record(item) for item in value]
    else:
        msg = (
            f"catalog is {type(value).__name__}, not a path, catalog document, or sequence of tasks"
        )
        raise TaskCatalogFormatError(msg)
    return tuple(_validated(task) for task in tasks)


def _catalog_path(target: str, value: str | os.PathLike[str]) -> Path:
    """Return ``value`` as a path, resolving a relative one against its module's directory."""
    path = Path(value)
    if path.is_absolute():
        return path
    module = sys.modules.get(target.partition(":")[0])
    module_file = getattr(module, "__file__", None)
    if not isinstance(module_file, str):
        msg = f"relative catalog path {str(path)!r} has no module directory to resolve against"
        raise TaskCatalogFormatError(msg)
    return Path(module_file).parent / path


def _document_tasks(document: Mapping[str, object], backend: str) -> list[object]:
    backends = document["backends"]
    tasks = backends.get(backend) if isinstance(backends, Mapping) else None
    if not isinstance(tasks, list):
        msg = f"catalog does not list backend {backend!r}"
        raise TaskCatalogFormatError(msg)
    return list[object](tasks)


def _task_record(item: object) -> object:
    if isinstance(item, TaskCatalogEntry):
        return item.to_catalog_dict()
    if isinstance(item, type) and issubclass(item, BaseTask):
        return task_catalog_entry_from_task(item).to_catalog_dict()
    return item


def _validated(task: object) -> _TaskRecord:
    if not isinstance(task, Mapping):
        msg = f"catalog task is {type(task).__name__}, not a task object"
        raise TaskCatalogFormatError(msg)
    record = {key: value for key, value in task.items() if key not in RUNTIME_TASK_FIELDS}
    try:
        return TaskInfo.model_validate(record).model_dump(
            mode="json", exclude=set(RUNTIME_TASK_FIELDS)
        )
    except ValidationError as error:
        msg = f"catalog task {record.get('name')!r} is malformed: {error.error_count()} errors"
        raise TaskCatalogFormatError(msg) from error
