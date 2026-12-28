"""Helpers for resolving runtime file paths across host and container modes."""

from __future__ import annotations

import keyword
import logging
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.common.config.paths import (
    CALIB_DATA_BASE,
    CALIB_DATA_PATH_ENV,
    FIGURE_PREVIEW_CACHE_DIR_NAME,
    FIGURE_PREVIEW_CACHE_MARK,
    IMPORT_STAGING_DIR_NAME,
    PROJECTS_DATA_DIR_NAME,
    SERVICE_DIR,
    TEMPLATES_DIR,
    env_dir,
    resolve_calib_data_base,
    resolve_figure_preview_cache_dir,
)
from qdash.plugin_sdk.runtime import resolve_runtime_base_path

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

REPO_WORKFLOW_DIR = Path("src/qdash/workflow")

logger = logging.getLogger(__name__)


def _env_path(name: str) -> Path | None:
    """Resolve the env var to an absolute Path, or None if it is unset."""
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value is not None and value != "" else None


# Files only the core qdash.workflow.calibtasks package holds; a task directory has none.
_CORE_CALIBTASKS_MARKERS = ("__init__.py", "loader.py", "extensions.py")
_CORE_CALIBTASKS_TAIL = ("qdash", "workflow", "calibtasks")
_warned_core_calibtasks: set[Path] = set()


def is_core_calibtasks_package(path: Path) -> bool:
    """Return whether ``path`` is the core ``qdash.workflow.calibtasks`` package itself.

    Releases before 1.12.0 kept the built-in tasks there, and their ``.env.example`` set
    ``CALIB_TASKS_PATH`` to it (``/app/source/qdash/workflow/calibtasks`` in the API
    container). The tasks now ship with the plugins, so that directory holds no backend
    directory and would hide every built-in task. A directory with any backend directory,
    or without the package's own modules, is a custom task directory.
    """
    if path.parts[-len(_CORE_CALIBTASKS_TAIL) :] != _CORE_CALIBTASKS_TAIL:
        return False
    if not all((path / marker).is_file() for marker in _CORE_CALIBTASKS_MARKERS):
        return False
    return not any(
        child.is_dir() and is_extension_module_name(child.name) for child in path.iterdir()
    )


def resolve_custom_calibtasks_path() -> Path | None:
    """Return the task directory an operator configured, or None for the built-in tasks.

    ``CALIB_TASKS_PATH`` (or the legacy ``CALTASKS_PATH``) names it; a path that does not
    exist is ignored. Without one, the API serves the built-in task catalog manifest and
    never reads the workflow task sources. The core task package an earlier release's
    ``.env.example`` named is ignored with a warning, so it cannot hide the plugin tasks.
    """
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH"):
        path = _env_path(name)
        if path is None or not path.exists():
            continue
        if is_core_calibtasks_package(path):
            if path not in _warned_core_calibtasks:
                _warned_core_calibtasks.add(path)
                logger.warning(
                    "%s=%s names the core qdash.workflow.calibtasks package, which holds no "
                    "tasks since 1.12.0; using the built-in plugin task catalog. Remove %s "
                    "from .env, or set it to a directory of custom tasks.",
                    name,
                    path,
                    name,
                )
            continue
        return path
    return None


CALIB_TASKS_EXTRA_PATHS_ENV = "CALIB_TASKS_EXTRA_PATHS"


def resolve_extra_calibtasks_paths() -> tuple[Path, ...]:
    """Return the custom task directories ``CALIB_TASKS_EXTRA_PATHS`` lists, in order.

    The value is an ``os.pathsep``-separated list (``:`` on Linux and macOS). Each
    directory mirrors the built-in layout, ``<backend>/**/*.py``, and adds to the built-in
    tasks instead of replacing them. Empty entries are skipped and repeated directories are
    kept once, at their first position. Directories that do not exist are returned too, so
    callers can report them; they contribute no tasks.
    """
    value = os.getenv(CALIB_TASKS_EXTRA_PATHS_ENV, "")
    entries = (entry.strip() for entry in value.split(os.pathsep))
    paths = (Path(entry).expanduser().resolve() for entry in entries if entry)
    return tuple(dict.fromkeys(paths))


def is_extension_module_name(name: str) -> bool:
    """Return whether a custom task directory loads a backend, package, or module of this name.

    The workflow imports, and the API catalog parses, only entries whose name (a module's
    without ``.py``) is a public Python identifier: hidden entries, names that start with
    ``_``, keywords, and names such as ``my-tasks`` are skipped by both.
    """
    return name.isidentifier() and not keyword.iskeyword(name) and not name.startswith("_")


def resolve_workflow_path(container_path: Path, relative_path: str) -> Path:
    """Resolve a workflow path for host and container execution."""
    return resolve_runtime_base_path(
        env_name=None,
        container_path=container_path,
        repo_local_path=REPO_WORKFLOW_DIR / relative_path,
    )


def resolve_workflow_templates_dir() -> Path:
    """Resolve the workflow templates directory."""
    return resolve_workflow_path(TEMPLATES_DIR, "templates")


def resolve_workflow_service_dir() -> Path:
    """Resolve the workflow service helpers directory."""
    return resolve_workflow_path(SERVICE_DIR, "service")


class PathOutsideCalibData(ValueError):
    """A path leaves the calibration data tree, or cannot name a file in it."""


def _host_calib_data_base() -> Path:
    """``CALIB_DATA_PATH``, normalized as the writers read it, else ``./calib_data``.

    The same normalization as ``resolve_calib_data_base`` keeps the files a process writes
    inside the tree it serves.
    """
    return env_dir(CALIB_DATA_PATH_ENV) or Path("calib_data").resolve()


def _calib_data_bases() -> tuple[Path, ...]:
    """The directories calibration data may live under, the one writers use first."""
    return tuple(
        dict.fromkeys((resolve_calib_data_base(), _host_calib_data_base(), CALIB_DATA_BASE))
    )


def calib_data_roots() -> tuple[Path, ...]:
    """Directories whose files the API may serve back to clients."""
    return tuple(dict.fromkeys(base.resolve() for base in _calib_data_bases()))


@contextmanager
def _refusing_unusable(path: str | Path) -> Generator[None, None, None]:
    """Refuse a path no calibration file has, and report a failed lookup of it the same way.

    A backslash is a path separator on Windows only, and a NUL never names a file. A name the
    filesystem rejects, such as one that is too long, fails in ``exists()`` or ``resolve()``.
    """
    text = str(path)
    if "\x00" in text or "\\" in text:
        raise PathOutsideCalibData(text)
    try:
        yield
    except PathOutsideCalibData:
        raise
    except (OSError, RuntimeError, ValueError) as err:  # RuntimeError: a link loop before 3.13
        raise PathOutsideCalibData(text) from err


def _relative_to_base(path: Path, base: Path) -> Path | None:
    if ".." not in path.parts and path.is_relative_to(base):
        return path.relative_to(base)
    # The root may be named through a symlink, such as /tmp on macOS, or the path through "..".
    resolved, root = path.resolve(), base.resolve()
    return resolved.relative_to(root) if resolved.is_relative_to(root) else None


def to_portable_calib_data_path(path: str | Path) -> str:
    """Return ``path`` as MongoDB stores it: a POSIX path relative to the calibration data root.

    The result, such as ``projects/p/chips/c/executions/20261226/001/fig/CheckRabi_Q00.png``,
    names the same file under any ``CALIB_DATA_PATH``, so a database moves between Docker and
    native installations with its files. ``resolve_calib_data_path`` turns it back into a file.

    An empty path stays empty and a relative path is only normalized. An absolute path without a
    portable form is returned unchanged: one outside every calibration data root, or an existing
    file under a root this process does not write to, which a relative path would not find.

    Raises:
        PathOutsideCalibData: If the path contains a backslash or a NUL, or is relative and
            contains ``..``.

    """
    if str(path) == "":
        return ""
    with _refusing_unusable(path):
        candidate = Path(path)
        if not candidate.is_absolute():
            if ".." in candidate.parts:
                raise PathOutsideCalibData(str(path))
            return candidate.as_posix()

        active, *others = _calib_data_bases()
        relative = _relative_to_base(candidate, active)
        if relative is None and not candidate.exists():
            relatives = (_relative_to_base(candidate, base) for base in others)
            relative = next((item for item in relatives if item is not None), None)
        return str(path) if relative is None else relative.as_posix()


def to_portable_calib_data_paths(paths: Iterable[str | Path]) -> list[str]:
    """Return each path as ``to_portable_calib_data_path`` stores it."""
    return [to_portable_calib_data_path(path) for path in paths]


def locate_calib_data_path(path: str | Path, base: Path) -> Path:
    """Return the file a stored path names when ``base`` holds the calibration data.

    Besides paths relative to the root, this maps the two older forms onto ``base``:
    ``/app/calib_data/...``, which containers stored, and ``calib_data/...``, which the
    project-scoped migration stored when it ran on a host with ``CALIB_DATA_PATH=./calib_data``.
    Any other absolute path is returned unchanged. The result is not checked for containment.
    """
    stored = Path(path)
    if stored.is_relative_to(CALIB_DATA_BASE):
        return base / stored.relative_to(CALIB_DATA_BASE)
    located = base / stored
    if stored.is_relative_to(CALIB_DATA_BASE.name) and not located.exists():
        return base / stored.relative_to(CALIB_DATA_BASE.name)
    return located


def resolve_calib_data_path(path: str | Path) -> Path:
    """Resolve a stored calibration data path to a file path of this process.

    A relative path, as ``to_portable_calib_data_path`` stores it, always resolves under the root
    this process writes to (``resolve_calib_data_base``), whether or not the file exists there.

    An absolute path comes from a record written before paths were stored relative, or from a file
    outside the root. It is returned unchanged when it exists; otherwise a path under the container
    mount point (``/app/calib_data``) is read through ``CALIB_DATA_PATH`` instead.

    The returned path need not exist, and it may leave the calibration data tree. Use
    ``resolve_served_calib_data_path`` to read the file and ``resolve_active_calib_data_path`` to
    write or delete it.

    Raises:
        PathOutsideCalibData: If the path contains a backslash or a NUL, is relative and contains
            ``..``, or cannot be looked up.

    """
    with _refusing_unusable(path):
        candidate = Path(path)
        if not candidate.is_absolute():
            if ".." in candidate.parts:
                raise PathOutsideCalibData(str(path))
            return locate_calib_data_path(candidate, resolve_calib_data_base())
        if candidate.exists() or not candidate.is_relative_to(CALIB_DATA_BASE):
            return candidate
        mapped = locate_calib_data_path(candidate, _host_calib_data_base())
        return mapped if mapped.exists() else candidate


# macOS finds a file under any letter case.
_FIGURE_PREVIEW_SHARD = re.compile(r"[0-9a-f]{2}", re.IGNORECASE)
_FIGURE_PREVIEW_FILE = re.compile(
    rf"[0-9a-f]{{64}}{re.escape(FIGURE_PREVIEW_CACHE_MARK)}\.(?:webp|png)"
    rf"|{re.escape(FIGURE_PREVIEW_CACHE_MARK)}-tmp\..*",
    re.IGNORECASE | re.DOTALL,
)


def _parts_below(path: Path, directory: Path) -> tuple[str, ...] | None:
    """The components of ``path`` below ``directory``, or None when it is not inside.

    Directories are compared by identity, because macOS finds one under any letter case and a
    link gives it another name. One that does not exist yet can only be compared by name.
    """
    try:
        identity = directory.stat()
    except OSError:
        identity = None
    name = os.path.normcase(directory)
    for ancestor in path.parents:
        same = os.path.normcase(ancestor) == name
        if not same and identity is not None:
            try:
                same = os.path.samestat(ancestor.stat(), identity)
            except OSError:
                continue
        if same:
            return path.parts[len(ancestor.parts) :]
    return None


def _is_figure_preview_cache_path(path: Path, roots: tuple[Path, ...]) -> bool:
    """Whether ``path`` belongs to the disk cache of resized figures, not to a task.

    The names the cache gives its files are refused everywhere, because a directory configured
    earlier keeps its entries. The default cache directory is refused under every root, even
    while another one is used. In a configured directory only the ``<shard>/<file>`` layout of
    the cache is refused, so naming a directory that also holds calibration data does not hide
    that data.
    """
    if _FIGURE_PREVIEW_FILE.fullmatch(path.name) is not None:
        return True
    for root in roots:
        parts = _parts_below(path, root)
        if parts is not None and parts[0].casefold() == FIGURE_PREVIEW_CACHE_DIR_NAME:
            return True
    try:
        cache_dir = resolve_figure_preview_cache_dir()
    except (OSError, RuntimeError):  # an unusable directory holds no cache
        return False
    parts = None if cache_dir is None else _parts_below(path, cache_dir)
    return (
        parts is not None
        and len(parts) == 2
        and _FIGURE_PREVIEW_SHARD.fullmatch(parts[0]) is not None
    )


def _resolve_within(path: str | Path, roots: tuple[Path, ...]) -> Path:
    with _refusing_unusable(path):
        located = resolve_calib_data_path(path)
        resolved = located.resolve()
        if not any(resolved.is_relative_to(root) for root in roots):
            raise PathOutsideCalibData(str(path))
        # A link may lead into the cache, or out of it when a shard is one.
        if any(_is_figure_preview_cache_path(form, roots) for form in {located, resolved}):
            raise PathOutsideCalibData(str(path))
        # Fail here, not in the caller's own check, when the file cannot be looked up.
        resolved.exists()
        return resolved


def resolve_active_calib_data_path(path: str | Path) -> Path:
    """Resolve a stored path to a file under the root this process writes to.

    Use it for a path to write or delete. ``..`` and symlinks are followed, and the result must
    stay under ``resolve_calib_data_base``; another calibration data root is refused too.

    Raises:
        PathOutsideCalibData: If the path leaves that root or cannot name a file.

    """
    return _resolve_within(path, (resolve_calib_data_base().resolve(),))


def _is_import_staging(resolved: Path) -> bool:
    """Whether a resolved path is in ``projects/<project_id>/import-staging`` of any root.

    Case is ignored, since on a case-insensitive filesystem another spelling opens the same
    file and ``resolve()`` keeps the spelling it was given.
    """
    for root in calib_data_roots():
        if not resolved.is_relative_to(root):
            continue
        parts = [part.casefold() for part in resolved.relative_to(root).parts[:3]]
        if len(parts) == 3 and (parts[0], parts[2]) == (
            PROJECTS_DATA_DIR_NAME,
            IMPORT_STAGING_DIR_NAME,
        ):
            return True
    return False


def resolve_served_calib_data_path(path: str | Path) -> Path:
    """Resolve a stored or client-supplied calibration data path for reading.

    Clients send back the paths task results list: relative to the calibration data root, or
    absolute in older records. The resolved file (``..`` and symlinks followed) must stay inside
    the calibration data tree; anything else is refused, so neither a request nor a stored record
    can reach arbitrary server files. An absolute path may name a file under any calibration data
    root, a relative one only under the root this process writes to. The API's cache of resized
    figures lies in the tree too, but it holds no calibration data and is refused.

    Uploaded calibration archives staged for import are private to their uploader, while some
    callers serve files without authentication, so they are refused like a path outside the tree.

    Raises:
        PathOutsideCalibData: If the path leaves the calibration data tree, names a preview
            cache file or a staged import archive, or cannot name a file.

    """
    resolved = (
        _resolve_within(path, calib_data_roots())
        if Path(path).is_absolute()
        else resolve_active_calib_data_path(path)
    )
    if _is_import_staging(resolved):
        raise PathOutsideCalibData(str(path))
    return resolved


def execution_calib_data_dir(username: str, execution_id: str) -> Path:
    """Resolve the calibration data directory for a specific execution.

    Equivalent to ``PathResolver.execution_data_dir`` in
    ``qdash.workflow.paths``, but usable from modules that should not depend
    on the workflow package.

    Args:
        username: Username the execution belongs to
        execution_id: Execution ID in the format "YYYYMMDD-NNN"

    Returns:
        Path to the execution's calibration data directory
        (``<CALIB_DATA_PATH or /app/calib_data> / username / date_str / index``).

    Raises:
        ValueError: If execution_id does not contain a "-" separator.

    """
    date_str, separator, index = execution_id.partition("-")
    if not separator:
        raise ValueError(
            f"execution_id must be in the format 'YYYYMMDD-NNN', got: {execution_id!r}"
        )
    return resolve_calib_data_base() / username / date_str / index
