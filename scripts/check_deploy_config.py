#!/usr/bin/env python3
"""Refuse a deploy whose ``.env`` still carries settings an earlier release's example set.

- ``DEFAULT_BACKEND=fake`` names the retired ``fake`` backend.
- ``CALIB_TASKS_PATH`` (or the legacy ``CALIBTASKS_PATH``) naming the checkout's
  ``src/qdash/workflow/calibtasks``, as the 1.11.0 ``.env.example`` did, hides the built-in
  tasks, which 1.12.0 ships in its plugins.
- ``CALIB_TASKS_PATH`` naming a directory that is missing, or that holds neither a
  ``task_catalog.json`` nor a backend directory, such as the pre-rename
  ``src/qdash/workflow/caltasks``. Compose creates a missing bind-mount source as an empty
  directory, which also hides the built-in tasks.

Each value is resolved the way Docker Compose resolves it: a variable set in the shell wins
over ``.env``, even when it is empty, and ``.env`` values are read with Compose's quoting,
comment, and ``${VAR}`` interpolation rules. A relative path is relative to the project
directory, the directory of the ``.env`` file. Stdlib only, so the Taskfile can call it with any
``python3`` before ``uv`` syncs anything, and without Docker.
"""

from __future__ import annotations

import argparse
import keyword
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

RETIRED_BACKEND = "fake"
MESSAGE = (
    "DEFAULT_BACKEND=fake is no longer supported. Set DEFAULT_BACKEND=qubex_emulator in .env "
    "(keep ENV unchanged to preserve existing Docker volumes)."
)
LEGACY_TASKS_DIR = Path("src/qdash/workflow/calibtasks")
TASKS_PATH_VARIABLES = ("CALIB_TASKS_PATH", "CALIBTASKS_PATH")
TASKS_PATH_MESSAGE = (
    "{name}={value} names src/qdash/workflow/calibtasks, which holds no tasks since QDash "
    "1.12.0: the built-in tasks ship in the plugins, and this setting would hide them. To use "
    "the built-in tasks, remove {name} from .env. For custom tasks, set it to another "
    "directory, or add them with CALIB_TASKS_EXTRA_PATHS."
)
TASKS_PATH_REMEDY = (
    "To use the built-in tasks, remove {name} from .env. For custom tasks, set it to a "
    "directory that holds a task_catalog.json or a backend directory such as qubex/, or add "
    "them with CALIB_TASKS_EXTRA_PATHS."
)
MISSING_TASKS_PATH_MESSAGE = (
    "{name}={value} names {path}, which does not exist. Docker Compose would create it as an "
    "empty directory and mount it in place of the built-in plugin tasks. " + TASKS_PATH_REMEDY
)
NOT_A_DIRECTORY_TASKS_PATH_MESSAGE = (
    "{name}={value} names {path}, which is not a directory. " + TASKS_PATH_REMEDY
)
UNREADABLE_TASKS_PATH_MESSAGE = (
    "{name}={value} names {path}, which cannot be read ({error}). " + TASKS_PATH_REMEDY
)
EMPTY_TASKS_PATH_MESSAGE = (
    "{name}={value} names {path}, which holds neither a task_catalog.json nor a backend "
    "directory inside it, so mounting it would hide the built-in plugin tasks. A directory "
    "left empty by an earlier deploy, such as the pre-rename src/qdash/workflow/caltasks, "
    "does this. " + TASKS_PATH_REMEDY
)
TASK_CATALOG_FILE = "task_catalog.json"

_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*)$")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The body of ${...}: NAME, optionally followed by an op (:- - :? ? :+ +) and its WORD.
_BRACED = re.compile(
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?[-?+])(?P<word>.*))?\Z", re.DOTALL
)
# A placeholder keeps an escaped \$ literal through interpolation.
_LITERAL_DOLLAR = "\x00"
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "$": _LITERAL_DOLLAR}


def _closing_brace(text: str, start: int) -> int | None:
    """Return the index of the ``}`` closing a ``${`` whose body starts at ``start``.

    Nested ``${...}`` in a default or alternative word are balanced, so
    ``${A:-${B:-fake}}`` closes at its last brace. None when the brace is never closed.
    """
    depth = 1
    index = start
    while index < len(text):
        if text.startswith("$$", index):
            index += 2
            continue
        if text.startswith("${", index):
            depth += 1
            index += 2
            continue
        if text[index] == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _expand_braced(body: str, lookup: Callable[[str], str | None]) -> str:
    """Expand the body of one ``${...}`` reference, recursing into its word."""
    match = _BRACED.match(body)
    if match is None:
        # Compose rejects an invalid reference; the deploy fails there anyway.
        return ""
    value = lookup(match.group("name"))
    op = match.group("op")
    if op is None:
        return value or ""
    unset_or_empty = value is None or (op.startswith(":") and value == "")
    if op.endswith("-"):
        return interpolate(match.group("word"), lookup) if unset_or_empty else value or ""
    if op.endswith("+"):
        return "" if unset_or_empty else interpolate(match.group("word"), lookup)
    # :? and ? fail Compose; the deploy fails there anyway, so read it as empty here.
    return value or ""


def interpolate(text: str, lookup: Callable[[str], str | None]) -> str:
    """Expand ``$NAME`` and ``${NAME...}``, including nested references, as Compose does."""
    out: list[str] = []
    index = 0
    while index < len(text):
        if text[index] != "$":
            out.append(text[index])
            index += 1
            continue
        if text.startswith("$$", index):
            out.append("$")
            index += 2
            continue
        if text.startswith("${", index):
            end = _closing_brace(text, index + 2)
            if end is None:
                # An unclosed reference is an error for Compose; keep it as text here.
                out.append(text[index:])
                break
            out.append(_expand_braced(text[index + 2 : end], lookup))
            index = end + 1
            continue
        name = _NAME.match(text, index + 1)
        if name is None:
            out.append("$")
            index += 1
            continue
        out.append(lookup(name.group(0)) or "")
        index = name.end()
    return "".join(out)


def _double_quoted(rest: str) -> str:
    """Return the body of a double-quoted value, up to its closing quote, with escapes applied."""
    out: list[str] = []
    index = 0
    while index < len(rest):
        char = rest[index]
        if char == "\\" and index + 1 < len(rest):
            out.append(_ESCAPES.get(rest[index + 1], "\\" + rest[index + 1]))
            index += 2
            continue
        if char == '"':
            break
        out.append(char)
        index += 1
    return "".join(out)


def parse_value(raw: str, lookup: Callable[[str], str | None]) -> str:
    """Return the value of one ``.env`` assignment's right-hand side."""
    if raw.startswith("'"):
        end = raw.find("'", 1)
        return raw[1:end] if end != -1 else raw[1:]
    if raw.startswith('"'):
        # Anything after the closing quote, such as a comment, is not part of the value.
        body = _double_quoted(raw[1:])
        return interpolate(body, lookup).replace(_LITERAL_DOLLAR, "$")
    # An unquoted value ends at a # that follows whitespace.
    value = re.split(r"\s#", raw, maxsplit=1)[0].strip()
    return interpolate(value, lookup)


def read_env_file(text: str, environ: Mapping[str, str]) -> dict[str, str]:
    """Return the assignments of a ``.env`` file, interpolated as Compose interpolates them.

    A reference resolves from the shell environment first, then from earlier assignments.
    """
    values: dict[str, str] = {}

    def lookup(name: str) -> str | None:
        if name in environ:
            return environ[name]
        return values.get(name)

    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = _ASSIGNMENT.match(line)
        if match is not None:
            values[match.group(1)] = parse_value(match.group(2), lookup)
    return values


def effective_value(name: str, env_file: Path, environ: Mapping[str, str]) -> str | None:
    """Return ``name`` as Compose sees it, or None when it is not set anywhere."""
    if name in environ:
        return environ[name]
    if not env_file.is_file():
        return None
    return read_env_file(env_file.read_text(encoding="utf-8"), environ).get(name)


def effective_backend(env_file: Path, environ: Mapping[str, str]) -> str | None:
    """Return ``DEFAULT_BACKEND`` as Compose sees it, or None when it is not set anywhere."""
    return effective_value("DEFAULT_BACKEND", env_file, environ)


def resolve_tasks_path(value: str, project_dir: Path) -> Path:
    """Return the host directory Compose bind-mounts for a task path ``value``.

    Compose resolves a relative bind-mount source against the project directory.
    """
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project_dir / path
    return path.resolve()


def is_legacy_tasks_path(value: str, project_dir: Path) -> bool:
    """Return whether ``value`` names the project's ``src/qdash/workflow/calibtasks``.

    ``./src/qdash/workflow/calibtasks``, ``src/qdash/workflow/calibtasks/``, and the
    absolute path all name it. An empty value selects the built-in tasks.
    """
    if value == "":
        return False
    return resolve_tasks_path(value, project_dir) == (project_dir / LEGACY_TASKS_DIR).resolve()


def is_backend_directory_name(name: str) -> bool:
    """Return whether the task loaders read a backend directory of this name.

    Mirrors ``qdash.common.config.path_resolver.is_extension_module_name``, which this
    stdlib-only script cannot import: hidden names, names starting with ``_`` (such as
    ``__pycache__``), keywords, and non-identifiers are skipped.
    """
    return name.isidentifier() and not keyword.iskeyword(name) and not name.startswith("_")


def _resolves_inside(candidate: Path, root: Path) -> bool:
    """Return whether ``candidate`` resolves to an existing entry strictly inside ``root``.

    The API refuses a backend directory that resolves outside the task directory, and a
    symlink out of the directory dangles inside the container's bind mount, so neither counts.
    """
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return resolved != root and resolved.is_relative_to(root)


def holds_tasks(root: Path) -> bool:
    """Return whether a resolved task directory has a ``task_catalog.json`` or a backend directory.

    Raises
    ------
    OSError
        When the directory cannot be listed.

    """
    catalog = root / TASK_CATALOG_FILE
    if catalog.is_file() and _resolves_inside(catalog, root):
        return True
    return any(
        is_backend_directory_name(child.name) and child.is_dir() and _resolves_inside(child, root)
        for child in root.iterdir()
    )


def unusable_tasks_path_error(name: str, value: str, project_dir: Path) -> str | None:
    """Return why the directory ``value`` names cannot serve as a task directory, or None."""
    path = resolve_tasks_path(value, project_dir)
    if not path.exists():
        return MISSING_TASKS_PATH_MESSAGE.format(name=name, value=value, path=path)
    if not path.is_dir():
        return NOT_A_DIRECTORY_TASKS_PATH_MESSAGE.format(name=name, value=value, path=path)
    try:
        has_tasks = holds_tasks(path)
    except OSError as err:
        return UNREADABLE_TASKS_PATH_MESSAGE.format(
            name=name, value=value, path=path, error=err.strerror or err
        )
    if not has_tasks:
        return EMPTY_TASKS_PATH_MESSAGE.format(name=name, value=value, path=path)
    return None


def legacy_tasks_path_errors(env_file: Path, environ: Mapping[str, str]) -> list[str]:
    """Return a message when the task directory Compose mounts would hide the built-in tasks.

    That is the legacy ``src/qdash/workflow/calibtasks``, or a directory that is missing or
    holds neither a ``task_catalog.json`` nor a backend directory.

    Compose mounts ``${CALIB_TASKS_PATH:-${CALIBTASKS_PATH:-...}}``, so ``CALIBTASKS_PATH``
    counts only while ``CALIB_TASKS_PATH`` is unset or empty.
    """
    # The project directory is where .env sits, even when .env links elsewhere.
    project_dir = env_file.parent.resolve()
    for name in TASKS_PATH_VARIABLES:
        value = effective_value(name, env_file, environ)
        if value is None or value == "":
            continue
        if is_legacy_tasks_path(value, project_dir):
            return [TASKS_PATH_MESSAGE.format(name=name, value=value)]
        error = unusable_tasks_path_error(name, value, project_dir)
        return [error] if error is not None else []
    return []


def main(argv: list[str] | None = None) -> int:
    """Exit 1 with a migration hint for each retired setting in effect."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument(
        "--skip-default-backend",
        action="store_true",
        help="do not check DEFAULT_BACKEND, for a task that sets it itself",
    )
    args = parser.parse_args(argv)
    errors = legacy_tasks_path_errors(args.env_file, os.environ)
    if not args.skip_default_backend and effective_backend(args.env_file, os.environ) == (
        RETIRED_BACKEND
    ):
        errors.insert(0, MESSAGE)
    for error in errors:
        sys.stderr.write(error + "\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
