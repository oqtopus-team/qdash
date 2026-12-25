"""Discover task source files under a backend directory and extract their tasks.

Sources are walked through ``ConfinedTree`` from the task base directory:
directory links are never followed, every component is opened without following
links, and a file link is read only when its target is a regular file inside the
walked directory. Each file is parsed from the descriptor the walk checked, never
reopened by path. Hidden entries, ``__pycache__``, ``__init__.py`` (unless a plugin
package is parsed whole), files over ``MAX_TASK_SOURCE_BYTES``, and files that are not
UTF-8 are skipped.

Results are ordered by relative path, so discovery is deterministic for a given
tree.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.api.lib.confined_tree import ConfinedTree
from qdash.api.lib.task_catalog.constants import ConstantCollector, default_import_roots
from qdash.api.lib.task_catalog.extraction import extract_tasks_from_source
from qdash.api.lib.task_catalog.parameter_helpers import installed_parameter_helpers
from qdash.common.config.path_resolver import is_extension_module_name

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from qdash.api.lib.confined_tree import TreeEntry
    from qdash.api.lib.task_catalog.parameter_helpers import ParameterHelpers
    from qdash.api.schemas.task_file import TaskInfo

logger = logging.getLogger(__name__)

MAX_TASK_SOURCE_BYTES: Final = 1_000_000


@dataclass
class TaskDiscovery:
    """Tasks discovered under a directory and the documentation declarations rejected."""

    tasks: list[TaskInfo] = field(default_factory=list)
    documentation_errors: list[str] = field(default_factory=list)


def discover_tasks(
    base_path: Path,
    directory: Path,
    collector: ConstantCollector | None = None,
    include: Callable[[str, bool], bool] | None = None,
    *,
    include_package_init: bool = False,
    helpers: ParameterHelpers | None = None,
) -> TaskDiscovery:
    """Return the tasks declared by the Python files under ``directory``.

    Parameters
    ----------
    base_path : Path
        Trusted task base directory; ``directory`` must be inside it.
    directory : Path
        Backend directory to scan. ``TaskInfo.file_path`` is relative to it.
    collector : ConstantCollector | None
        Constant resolver to share across calls. Defaults to one whose import
        roots are ``base_path`` followed by ``default_import_roots()``.
    include : Callable[[str, bool], bool] | None
        Filter for walked entries, called with the name and whether it is a
        directory. Defaults to ``is_task_entry``.
    include_package_init : bool
        Also parse ``__init__.py`` files, each ordered after the other entries of its
        directory, as a package's own classes register after the submodules it imports.
    helpers : ParameterHelpers | None
        Reads backend helper calls in parameter declarations. Defaults to the parameter
        helpers of the installed backend plugins, looked up once for the whole walk.

    """
    collector = collector or task_constant_collector(base_path)
    helpers = installed_parameter_helpers() if helpers is None else helpers
    tasks_by_file: list[tuple[tuple[tuple[int, str], ...], list[TaskInfo]]] = []
    discovery = TaskDiscovery()
    for entry in iter_python_files(base_path, directory, include):
        is_package_init = entry.parts[-1] == "__init__.py"
        if is_package_init and not include_package_init:
            continue
        relative = Path(*entry.parts)
        relative_path = str(relative)
        content = read_task_source(entry, relative_path)
        if content is None:
            continue
        extraction = extract_tasks_from_source(
            content, relative_path, collector, origin=directory / relative, helpers=helpers
        )
        # A package's __init__.py sorts after every sibling entry of its directory.
        sort_key = (
            *((0, part) for part in relative.parts[:-1]),
            (1, "") if is_package_init else (0, relative.parts[-1]),
        )
        tasks_by_file.append((sort_key, extraction.tasks))
        for error in extraction.documentation_errors:
            if error not in discovery.documentation_errors:
                discovery.documentation_errors.append(error)
    tasks_by_file.sort(key=lambda item: item[0])
    discovery.tasks = [task for _, file_tasks in tasks_by_file for task in file_tasks]
    return discovery


def task_constant_collector(base_path: Path) -> ConstantCollector:
    """Return a constant collector confined to ``base_path`` and ``sys.path`` roots."""
    return ConstantCollector(import_roots=(base_path, *default_import_roots()))


def iter_python_files(
    base_path: Path,
    directory: Path,
    include: Callable[[str, bool], bool] | None = None,
) -> Generator[TreeEntry, None, None]:
    """Yield the Python files under ``directory`` opened for reading.

    Each entry carries the descriptor that was checked, valid until the
    iteration advances. Entries that cannot be read are skipped and logged.
    ``include`` filters walked entries and defaults to ``is_task_entry``.
    """
    try:
        tree = open_task_tree(base_path, directory)
    except OSError as exc:
        logger.warning("Cannot open task directory %s: %s", directory, exc)
        return
    with tree:
        for entry in tree.walk(include=include or is_task_entry, skip_unreadable=True):
            if not entry.is_dir:
                yield entry


def open_task_tree(base_path: Path, directory: Path) -> ConfinedTree:
    """Open ``directory``, reaching it from ``base_path`` without following links.

    Raises
    ------
    OSError
        If ``directory`` is outside ``base_path`` or cannot be opened confined.

    """
    trusted_base = Path(os.path.realpath(base_path))
    # abspath() is lexical on purpose; Path.resolve() would follow links.
    target = Path(os.path.abspath(directory))  # noqa: PTH100
    # Preserve the checked directory name: resolving it again could turn a
    # replaced backend into a new, outside trusted root.
    lexical_base = Path(os.path.abspath(base_path))  # noqa: PTH100
    for base in (lexical_base, trusted_base):
        if target.is_relative_to(base):
            return ConfinedTree(trusted_base, target.relative_to(base).parts)
    raise OSError(f"Task directory outside configured base: {directory}")


def is_task_entry(name: str, is_dir: bool) -> bool:
    """Return whether a walked entry may contain or be a task source."""
    if name.startswith(".") or name == "__pycache__":
        return False
    return is_dir or name.endswith(".py")


def is_extension_task_entry(name: str, is_dir: bool) -> bool:
    """Return whether the workflow imports this entry of a ``CALIB_TASKS_EXTRA_PATHS`` directory.

    Directories and module stems must be public Python identifiers, as in
    ``qdash.workflow.calibtasks.extensions``; ``_private.py``, ``_helpers/`` and
    ``my-task.py`` are skipped.
    """
    if is_dir:
        return is_extension_module_name(name)
    return name.endswith(".py") and is_extension_module_name(name.removesuffix(".py"))


def read_task_source(entry: TreeEntry, relative_path: str) -> str | None:
    """Read a task file from the descriptor the walk opened and checked."""
    if entry.fd is None:
        return None
    if entry.stat.st_size > MAX_TASK_SOURCE_BYTES:
        logger.warning("Skipping large file: %s", relative_path)
        return None
    try:
        with open(entry.fd, "rb", closefd=False) as source:
            data = source.read(MAX_TASK_SOURCE_BYTES + 1)
        if len(data) > MAX_TASK_SOURCE_BYTES:
            logger.warning("Skipping large file: %s", relative_path)
            return None
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        logger.warning("Failed to read file: %s", relative_path)
        return None
