"""Checks of the data a plugin ships, shared by :mod:`qdash.plugin_sdk.testing`.

These follow how QDash reads a plugin's task knowledge, declared task catalogs, and topology
templates, without importing the QDash server: each helper raises ``AssertionError`` where
QDash would log and skip the plugin's data.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NoReturn

from pydantic import ValidationError

from qdash.plugin_sdk.catalog import (
    TASK_CATALOG_VERSION,
    TaskCatalogEntry,
    task_catalog_entry_from_task,
)
from qdash.plugin_sdk.task import BaseTask

if TYPE_CHECKING:
    from qdash.plugin_sdk.plugin import KnowledgeSpec

KNOWLEDGE_JSON: Final = "task-knowledge.json"
KNOWLEDGE_SCHEMA_VERSION: Final = 1
KNOWLEDGE_TASK_FILES: Final = ("task.md", "index.md")
# Directories QDash's Markdown knowledge reader never descends into.
_KNOWLEDGE_SKIP_DIRS: Final = frozenset({".git", ".github", "node_modules", "__pycache__", "tests"})
_FRONTMATTER_RE: Final = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)(.*)\Z", re.DOTALL)
TOPOLOGY_SUFFIXES: Final = (".yaml", ".yml")
# Fields the API fills in when it lists a task; a catalog's values for them are dropped.
_RUNTIME_TASK_FIELDS: Final = frozenset({"category", "enabled"})


def fail(message: str) -> NoReturn:
    raise AssertionError(message)


def check(condition: object, message: str) -> None:
    if not condition:
        fail(message)


def resolve_reference(owner: str, reference: str) -> object:
    """Import ``"<module>:<attribute.path>"`` and return the attribute."""
    module_name, _, attribute = reference.partition(":")
    try:
        target: object = importlib.import_module(module_name)
    except Exception as err:
        fail(f"{owner} module {module_name!r} cannot be imported: {err!r}")
    for part in attribute.split("."):
        if not hasattr(target, part):
            fail(f"{owner} reference {reference!r} names a missing attribute {part!r}")
        target = getattr(target, part)
    return target


def knowledge_root(owner: str, knowledge: KnowledgeSpec) -> Path | None:
    """Return the path ``knowledge.root`` names, resolved as QDash resolves it."""
    if ":" not in knowledge.root:
        try:
            spec = importlib.util.find_spec(knowledge.root)
        except (ImportError, ValueError) as err:
            fail(f"{owner} root package {knowledge.root!r} cannot be found: {err!r}")
        if spec is None:
            fail(f"{owner} root package {knowledge.root!r} cannot be found")
        locations = list(spec.submodule_search_locations or ())
        check(locations, f"{owner} root {knowledge.root!r} is a module, not a package directory")
        return Path(locations[0])
    target = resolve_reference(f"{owner} root", knowledge.root)
    if callable(target) and not isinstance(target, str | os.PathLike):
        try:
            target = target()
        except Exception as err:
            fail(f"{owner} root resolver {knowledge.root!r} raised {err!r}")
    if target is None:
        return None
    if not isinstance(target, str | os.PathLike):
        fail(f"{owner} root {knowledge.root!r} gave {type(target).__name__}, not a path")
    return Path(target)


def _is_knowledge_task_dir(path: Path) -> bool:
    return path.is_dir() and any((path / name).is_file() for name in KNOWLEDGE_TASK_FILES)


def knowledge_task_dirs(root: Path) -> list[Path]:
    """Return the ``<TaskName>/`` and ``<category>/<TaskName>/`` task directories of ``root``."""
    found: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in _KNOWLEDGE_SKIP_DIRS or child.name.startswith("."):
            continue
        if _is_knowledge_task_dir(child):
            found.append(child)
            continue
        found.extend(task for task in sorted(child.iterdir()) if _is_knowledge_task_dir(task))
    return found


def _check_json_file(owner: str, path: Path) -> None:
    """Assert that ``path`` has the shape QDash requires of a ``task-knowledge.json``.

    Each entry is an object with a non-empty string ``name``, the one field QDash requires.
    """
    try:
        document: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        fail(f"{owner} {path} is not readable UTF-8 JSON: {err}")
    if not isinstance(document, dict):
        fail(f"{owner} {path} must contain a JSON object, not {type(document).__name__}")
    entries: object = document
    if "schema_version" in document or "tasks" in document:
        version = document.get("schema_version")
        check(
            version == KNOWLEDGE_SCHEMA_VERSION,
            f"{owner} {path} has unsupported schema_version {version!r}; "
            f"expected {KNOWLEDGE_SCHEMA_VERSION}",
        )
        entries = document.get("tasks")
    if not isinstance(entries, dict):
        fail(f"{owner} {path} tasks must be a JSON object of entries by task name")
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            fail(f"{owner} {path} entry {key!r} must be a JSON object")
        name = entry.get("name")
        check(
            isinstance(name, str) and name,
            f"{owner} {path} entry {key!r} needs a non-empty string 'name'",
        )


def _check_task_markdown(owner: str, task_dir: Path) -> None:
    """Assert that QDash's Markdown reader keeps the task of ``task_dir`` instead of skipping it.

    The reader skips a task whose Markdown is not UTF-8, whose frontmatter is not closed, or
    that has no ``# <TaskName>`` title. It also parses the frontmatter as YAML, which this
    check, needing no YAML library, does not.
    """
    path = next(task_dir / name for name in KNOWLEDGE_TASK_FILES if (task_dir / name).is_file())
    label = f"{owner} task {task_dir.name} ({path.name})"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        fail(f"{label} is not readable UTF-8 text: {err}")
    if text.startswith("---"):
        match = _FRONTMATTER_RE.match(text)
        if match is None:
            fail(f"{label} has YAML frontmatter without a closing '---' line")
        text = match.group(2)
    title = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), "")
    check(title, f"{label} has no '# <TaskName>' title; QDash would skip the task")


def check_knowledge_path(owner: str, root: Path) -> None:
    """Assert that ``root`` holds task knowledge QDash can read."""
    check(root.exists(), f"{owner} root {root} does not exist")
    if root.is_file():
        _check_json_file(owner, root)
        return
    if (root / KNOWLEDGE_JSON).is_file():
        _check_json_file(owner, root / KNOWLEDGE_JSON)
        return
    task_dirs = knowledge_task_dirs(root)
    check(
        task_dirs,
        f"{owner} root {root} holds neither {KNOWLEDGE_JSON} nor a <TaskName>/task.md task "
        "directory; check that the package ships its knowledge files",
    )
    for task_dir in task_dirs:
        _check_task_markdown(owner, task_dir)


def _catalog_path(owner: str, target: str, value: str | os.PathLike[str]) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    module_file = getattr(sys.modules.get(target.partition(":")[0]), "__file__", None)
    if not isinstance(module_file, str):
        fail(
            f"{owner} relative catalog path {str(path)!r} has no module directory to resolve against"
        )
    return Path(module_file).parent / path


def _document_tasks(owner: str, document: object, backend: str) -> list[object]:
    if not isinstance(document, Mapping):
        fail(f"{owner} catalog is not a JSON object")
    version = document.get("version")
    check(
        version == TASK_CATALOG_VERSION,
        f"{owner} catalog version {version!r} is not {TASK_CATALOG_VERSION}",
    )
    backends = document.get("backends")
    if not isinstance(backends, Mapping) or not all(
        isinstance(name, str)
        and isinstance(tasks, list)
        and all(isinstance(task, Mapping) for task in tasks)
        for name, tasks in backends.items()
    ):
        fail(f"{owner} catalog backends must map names to lists of task objects")
    tasks = backends.get(backend)
    if not isinstance(tasks, list):
        fail(f"{owner} catalog does not list backend {backend!r}")
    return list(tasks)


def _task_record(owner: str, item: object) -> Mapping[str, Any]:
    if isinstance(item, TaskCatalogEntry):
        return item.to_catalog_dict()
    if isinstance(item, type) and issubclass(item, BaseTask):
        try:
            return task_catalog_entry_from_task(item).to_catalog_dict()
        except (TypeError, ValueError) as err:
            fail(f"{owner} catalog task {item.__name__} cannot be described: {err}")
    if not isinstance(item, Mapping):
        fail(f"{owner} catalog task is {type(item).__name__}, not a task object")
    return item


def _validated_task_name(owner: str, record: Mapping[str, Any]) -> str:
    """Validate ``record`` as the API's task listing does and return its name."""
    label = f"{owner} catalog task {record.get('name')!r}"
    # The API requires file_path, which TaskCatalogEntry defaults; it ignores unknown keys.
    check("file_path" in record, f"{label} lacks 'file_path', which the QDash API requires")
    fields = {
        key: value
        for key, value in record.items()
        if key in TaskCatalogEntry.model_fields and key not in _RUNTIME_TASK_FIELDS
    }
    try:
        return TaskCatalogEntry.model_validate(fields).name
    except ValidationError as err:
        fail(f"{label} is malformed: {err}")


def task_catalog_names(owner: str, target: str, backend: str) -> tuple[str, ...]:
    """Resolve a declared catalog as the QDash API does and return the task names it lists."""
    value = resolve_reference(owner, target)
    if callable(value) and not isinstance(value, type):
        try:
            value = value()
        except Exception as err:
            fail(f"{owner} catalog callable {target!r} raised {err!r}")
    if isinstance(value, str | os.PathLike):
        path = _catalog_path(owner, target, value)
        try:
            document: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
            fail(f"{owner} catalog file {path} is not readable UTF-8 JSON: {err}")
        tasks = _document_tasks(owner, document, backend)
    elif isinstance(value, Mapping):
        tasks = _document_tasks(owner, value, backend)
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes):
        tasks = list(value)
    else:
        fail(
            f"{owner} catalog is {type(value).__name__}, not a path, catalog document, or "
            "sequence of tasks"
        )
    return tuple(_validated_task_name(owner, _task_record(owner, task)) for task in tasks)


def topology_ids(owner: str, directory: object) -> tuple[str, ...]:
    """Assert that ``directory`` holds topology files QDash reads; return their IDs."""
    if not (isinstance(directory, Path) and directory.is_dir()):
        fail(f"{owner} topologies_dir_resolver returned {directory!r}, not an existing directory")
    root = directory.resolve()
    found: dict[str, Path] = {}
    for suffix in TOPOLOGY_SUFFIXES:
        for path in sorted(directory.glob(f"*{suffix}")):
            label = f"{owner} topology {path.name}"
            try:
                # strict: a dangling link or a symlink loop raises instead of resolving.
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError) as err:
                fail(f"{label} cannot be resolved; QDash would skip it: {err}")
            check(
                resolved.is_relative_to(root),
                f"{label} resolves to {resolved}, outside {root}; QDash would skip it",
            )
            check(resolved.is_file(), f"{label} is not a file")
            try:
                text = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as err:
                fail(f"{label} is not readable UTF-8 text: {err}")
            check(text.strip(), f"{label} is empty")
            found.setdefault(path.stem, path)
    check(
        found,
        f"{owner} topologies directory {directory} holds no *.yaml or *.yml topology; check "
        "that the package ships its topology files",
    )
    return tuple(sorted(found))


def check_metrics_file(owner: str, path: object) -> None:
    """Assert that ``path`` is a readable, non-empty ``metrics.yaml`` file.

    The content is not parsed, so the conformance kit needs no YAML library; QDash validates
    the metric definitions when it merges them into its configuration.
    """
    check(
        isinstance(path, Path),
        f"{owner} metrics_path_resolver returned {path!r}, not a Path or None",
    )
    if not isinstance(path, Path):
        return
    check(path.is_file(), f"{owner} metrics_path_resolver returned {path}, not an existing file")
    try:
        content = path.read_bytes()
    except OSError as err:
        fail(f"{owner} metrics file {path} cannot be read: {err!r}")
    check(content.strip(), f"{owner} metrics file {path} is empty")
