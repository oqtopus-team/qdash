#!/usr/bin/env python3
"""Refuse a deploy whose ``.env`` still carries settings an earlier release's example set.

- ``DEFAULT_BACKEND=fake`` names the retired ``fake`` backend.
- ``config/app/backend.yaml`` without the ``config/app/plugins.yaml`` that replaced it.
- ``CALIB_TASKS_PATH`` (or the legacy ``CALIBTASKS_PATH``) naming the checkout's
  ``src/qdash/workflow/calibtasks``, as the 1.11.0 ``.env.example`` did, hides the built-in
  tasks, which 1.12.0 ships in its plugins.
- ``CALIB_TASKS_PATH`` naming a directory that is missing, or that holds neither a
  ``task_catalog.json`` nor a backend directory, such as the pre-rename
  ``src/qdash/workflow/caltasks``. Compose creates a missing bind-mount source as an empty
  directory, which also hides the built-in tasks.
- A host directory of the layout before ``data/`` (``./config.local``, ``./calib_data``,
  ``./mongo_data``, ``./postgres_data``, ``./qubex-config``, or ``./config/qubex-config``) that
  still holds files while its variable is unset and its new default (``./config.d`` or a
  directory under ``./data``) is absent or empty. Compose would mount the empty new default and
  the stack would start without that data. ``scripts/migrate-layout.sh`` moves the directories;
  setting the variable in ``.env``, even to the legacy path, keeps them where they are. A
  ``QDASH_HOME`` outside the project directory places the defaults there on purpose, so the
  project's legacy directories are not checked.
- ``MONGO_DATA_PATH`` or ``POSTGRES_DATA_PATH`` naming the project's legacy ``./mongo_data/data/db``,
  ``./mongo_data``, or ``./postgres_data`` while that directory is absent or empty and
  ``data/mongo/db`` or ``data/postgres`` holds files, as an interrupted migration leaves them. The
  stack would start an empty database beside the real one.
- MongoDB files directly in ``data/mongo``, where development builds before 1.13.0 kept them, while
  ``MONGO_DATA_PATH`` is unset and ``data/mongo/db``, which Compose mounts, is absent or empty.
- A Compose home, ``QDASH_HOME`` or else the project directory, that is the home of a native
  ``qdash server start`` instance, whose database and credentials Compose must not share.
- Compose files (``COMPOSE_FILE``, or the ``--file`` options given here) that combine the overlays
  of two backends. Each replaces the ``api`` image and ``DEFAULT_BACKEND``, so Compose would
  silently run the API of the last one only.
- Compose files that name ``deploy/compose.build.yaml`` after a backend overlay, whose API image
  the source build would replace.

Each value is resolved the way Docker Compose resolves it: a variable set in the shell wins
over ``.env``, even when it is empty, ``COMPOSE_ENV_FILES`` and ``COMPOSE_DISABLE_ENV_FILE``
select the env files, and their values are read with Compose's quoting, comment, and ``${VAR}``
interpolation rules. A relative path is relative to the project directory: the current directory,
or that of the file ``--env-file`` names. Stdlib only, so a deploy can call it with any
``python3`` before ``uv`` syncs anything, and without Docker.
"""

from __future__ import annotations

import argparse
import errno
import keyword
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

RETIRED_BACKEND = "fake"
MESSAGE = (
    "DEFAULT_BACKEND=fake is no longer supported. Set DEFAULT_BACKEND=qubex_emulator in .env "
    "(keep ENV unchanged to preserve existing Docker volumes)."
)
BACKEND_YAML_MESSAGE = (
    "config/app/backend.yaml is no longer loaded; rename it to config/app/plugins.yaml"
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


_ANY_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*([=:])\s*(.*)$")


@dataclass(frozen=True)
class EnvEntry:
    """One assignment of a ``.env`` file, ``NAME=value`` or the YAML-like ``NAME: value``.

    ``raw`` is the right-hand side on the assignment's own line; ``multiline`` marks a quoted
    value that continues on the following lines.
    """

    number: int
    name: str
    separator: str
    raw: str
    multiline: bool


def _closing_quote(text: str, quote: str, start: int) -> int | None:
    """Return the index of the quote closing a value, as Compose finds it, or None.

    Compose skips a quote right after a backslash, in single and double quotes alike.
    """
    for index in range(start, len(text)):
        if text[index] == quote and (index == 0 or text[index - 1] != "\\"):
            return index
    return None


def scan_env_entries(text: str) -> list[EnvEntry]:
    """Return the assignments of ``.env`` text, never reading a line inside a quoted value.

    A quoted value that does not close on its line continues until the line holding its
    closing quote, so a ``NAME=value`` line inside it is part of the value, not an assignment.
    """
    entries: list[EnvEntry] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        number = index
        if line.lstrip().startswith("#"):
            continue
        match = _ANY_ASSIGNMENT.match(line)
        if match is None:
            continue
        name, separator, raw = match.group(1), match.group(2), match.group(3)
        multiline = False
        if raw[:1] in ("'", '"') and _closing_quote(raw, raw[0], 1) is None:
            multiline = True
            while index < len(lines):
                closed = _closing_quote(lines[index], raw[0], 0) is not None
                index += 1
                if closed:
                    break
        entries.append(EnvEntry(number, name, separator, raw, multiline))
    return entries


def read_env_file(
    text: str, environ: Mapping[str, str], inherited: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return the assignments of a ``.env`` file, interpolated as Compose interpolates them.

    A reference resolves from the shell environment first, then from earlier assignments,
    which ``inherited`` holds for the env files read before this one. ``NAME=value`` and
    ``NAME: value`` both assign, and a leading byte order mark is ignored.
    """
    values: dict[str, str] = dict(inherited or {})

    def lookup(name: str) -> str | None:
        if name in environ:
            return environ[name]
        return values.get(name)

    for entry in scan_env_entries(text.removeprefix("\ufeff")):
        values[entry.name] = parse_value(entry.raw, lookup)
    return values


# The spellings of true that Compose accepts (Go's strconv.ParseBool); it rejects others.
TRUE_VALUES = frozenset({"1", "t", "T", "true", "TRUE", "True"})


def _is_readable_env_file(path: Path) -> bool:
    """Whether ``path`` exists and is no directory; ``/dev/null`` is a valid, empty env file."""
    return path.exists() and not path.is_dir()


class MissingEnvFileError(ValueError):
    """``COMPOSE_ENV_FILES`` names a file that Compose cannot read."""


def compose_env_files(project_dir: Path, environ: Mapping[str, str]) -> list[Path]:
    """The env files Compose reads, in order; both variables count only in the shell.

    ``COMPOSE_ENV_FILES`` replaces ``.env``, and ``COMPOSE_DISABLE_ENV_FILE`` drops only ``.env``.

    Raises:
        MissingEnvFileError: ``COMPOSE_ENV_FILES`` names a missing file, which Compose refuses
            too. Only the default ``.env`` may be missing.
    """
    named = [name for name in environ.get("COMPOSE_ENV_FILES", "").split(",") if name]
    if named:
        missing = [name for name in named if not _is_readable_env_file(project_dir / name)]
        if missing:
            msg = (
                f"COMPOSE_ENV_FILES names {', '.join(map(repr, missing))}, which is not a file in "
                f"{project_dir.resolve()}. Create it, or remove it from COMPOSE_ENV_FILES; the "
                "names are separated by commas without spaces."
            )
            raise MissingEnvFileError(msg)
        return [project_dir / name for name in named]
    if environ.get("COMPOSE_DISABLE_ENV_FILE") in TRUE_VALUES:
        return []
    return [project_dir / ".env"]


def compose_environment(env_files: Sequence[Path], environ: Mapping[str, str]) -> dict[str, str]:
    """The variables Compose sees: the env files, a later one winning, then the shell."""
    values: dict[str, str] = {}
    for path in env_files:
        if _is_readable_env_file(path):
            values = read_env_file(path.read_text(encoding="utf-8"), environ, values)
    return {**values, **environ}


def resolve_host_path(value: str, project_dir: Path) -> Path:
    """Return the host directory Compose bind-mounts for a path ``value``.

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
    return resolve_host_path(value, project_dir) == (project_dir / LEGACY_TASKS_DIR).resolve()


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
    path = resolve_host_path(value, project_dir)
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


def legacy_tasks_path_errors(project_dir: Path, settings: Mapping[str, str]) -> list[str]:
    """Return a message when the task directory Compose mounts would hide the built-in tasks.

    That is the legacy ``src/qdash/workflow/calibtasks``, or a directory that is missing or
    holds neither a ``task_catalog.json`` nor a backend directory.

    Compose mounts ``${CALIB_TASKS_PATH:-${CALIBTASKS_PATH:-...}}``, so ``CALIBTASKS_PATH``
    counts only while ``CALIB_TASKS_PATH`` is unset or empty.
    """
    for name in TASKS_PATH_VARIABLES:
        value = settings.get(name)
        if value is None or value == "":
            continue
        if is_legacy_tasks_path(value, project_dir):
            return [TASKS_PATH_MESSAGE.format(name=name, value=value)]
        error = unusable_tasks_path_error(name, value, project_dir)
        return [error] if error is not None else []
    return []


@dataclass(frozen=True)
class LegacyDirectory:
    """A host directory whose Compose default moved under the ``data/`` layout.

    ``variables`` is the fallback chain Compose reads, such as
    ``${QUBEX_CONFIG_PATH:-${CONFIG_PATH:-./data/plugins/qubex}}``; any non-empty one names
    the directory explicitly. ``legacy`` lists the earlier defaults, relative to the project
    directory, in the order they are checked.
    """

    variables: tuple[str, ...]
    legacy: tuple[str, ...]
    target: str


LEGACY_DIRECTORIES = (
    LegacyDirectory(
        ("QDASH_CONFIG_OVERRIDE_DIR", "QDASH_CONFIG_OVERRIDE_PATH"), ("config.local",), "config.d"
    ),
    LegacyDirectory(("CALIB_DATA_PATH",), ("calib_data",), "data/calib"),
    # A ./mongo_data without data/db still holds MongoDB files of some other layout.
    LegacyDirectory(("MONGO_DATA_PATH",), ("mongo_data/data/db", "mongo_data"), "data/mongo/db"),
    LegacyDirectory(("POSTGRES_DATA_PATH",), ("postgres_data",), "data/postgres"),
    LegacyDirectory(
        ("QUBEX_CONFIG_PATH", "CONFIG_PATH"),
        ("qubex-config", "config/qubex-config"),
        "data/plugins/qubex",
    ),
)
PLACEHOLDER_FILES = frozenset({".gitkeep"})
LEGACY_LAYOUT_MESSAGE = (
    "These directories of the layout before data/ still hold files, but Compose now mounts "
    "the new default, which is absent or empty, so QDash would start without them:\n"
    "{findings}\n"
    "{move}\n"
    "Or keep a directory where it is by setting its variable in .env, for example {example}."
)


MOVE_BY_SCRIPT = (
    "Move them to the new layout with the stack stopped (docker compose down):\n"
    "  bash scripts/migrate-layout.sh --dry-run\n"
    "  bash scripts/migrate-layout.sh --execute   # or: mise run migrate-layout -- --execute"
)
MOVE_BY_HAND = (
    "Move them to the new layout by hand with the stack stopped (docker compose down). Do not run "
    "scripts/migrate-layout.sh: it could point MONGO_DATA_PATH at ./data/mongo/db, which is, or "
    "may be, the database of a native qdash server start instance."
)
DATABASE_VARIABLES = frozenset({"MONGO_DATA_PATH", "POSTGRES_DATA_PATH"})
SPLIT_DATABASE_MESSAGE = (
    "{name}={value} names {configured}, which is absent or empty, while {target} {state}. Docker "
    "Compose would start an empty database in {configured} and leave {target} unused. {remedy}"
)
STOP_STACK = "Stop the stack (docker compose --profile '*' down), then "
MIGRATE_COMMAND = "bash scripts/migrate-layout.sh --execute"
FILE_REMEDY = STOP_STACK + "set {name}={target} in {env_file} before deploying."
MIGRATE_REMEDY = (
    STOP_STACK + "finish the migration with " + MIGRATE_COMMAND + ", or set {name}={target} in "
    "{env_file}, before deploying."
)
# The shell wins over the env files, and migrate-layout.sh refuses a legacy path it exports.
SHELL_REMEDY = (
    STOP_STACK + "run unset {name}, because the shell exports it and wins over {env_file}, and set "
    "{name}={target} in {env_file} before deploying. To keep it in the shell, export "
    "{name}={target} there instead."
)
SHELL_MIGRATE_REMEDY = (
    " Only after that, run " + MIGRATE_COMMAND + " to move any other directories; it refuses while "
    "the shell exports the legacy path."
)
UNKNOWN_OWNER_REMEDY = (
    "This check cannot tell whether {target} is the database of a native qdash server start "
    "instance, which Compose must not share: {path} cannot be inspected ({error}). Make the "
    "directories on the way to it searchable, or run this as a user who can read them, then check "
    "again. Until you have confirmed that no native instance owns {target}, do not point {name} at "
    "it and do not run scripts/migrate-layout.sh."
)


MONGO_ROOT = "data/mongo"
MONGO_DATABASE = "db"
MISPLACED_MONGO_MESSAGE = (
    "{root} holds files directly, but Compose now mounts {root}/db, which is absent or "
    "empty, so QDash would start with an empty database (MONGO_DATA_PATH is not set). Stop the "
    "stack (docker compose down) and move those files into {root}/db, or keep them in place with "
    "MONGO_DATA_PATH={root} in .env."
)
UNREADABLE_MONGO_MESSAGE = (
    "{root} cannot be inspected ({error}), so this check cannot tell whether it holds MongoDB files "
    "outside {root}/db, which Compose now mounts and would create empty (MONGO_DATA_PATH is not "
    "set). Make it and the directories above it readable and searchable, run this as a user who "
    "can read it, or set MONGO_DATA_PATH in .env to the database directory."
)
# Only `qdash server start` writes these. Its database is in data/mongo/db, as that of Compose is.
NATIVE_MARKERS = ("data/mongo/qdash-mongod.json", "config/mongo-credentials.json")
NATIVE_HOME_MESSAGE = (
    "{home} is the home of a native qdash server start instance: it holds {marker}. Docker "
    "Compose cannot share it, because the native instance runs its own mongod on data/mongo/db "
    "with credentials it generated. Set QDASH_HOME to another directory."
)


def has_content(path: Path, ignored: frozenset[str] = frozenset()) -> bool:
    """Return whether ``path`` holds anything but placeholders and empty directories.

    Entries directly in ``path`` whose name is in ``ignored`` do not count.

    A ``.gitkeep`` that earlier checkouts tracked does not count, and neither does a directory
    tree that holds nothing else. A symlink counts as content and is not followed.

    Raises
    ------
    OSError
        When a directory cannot be listed, such as a database directory owned by the
        container's user.

    """
    for child in path.iterdir():
        if child.name in ignored:
            continue
        if child.is_symlink():
            return True
        if child.is_dir():
            if has_content(child):
                return True
            continue
        if child.name not in PLACEHOLDER_FILES:
            return True
    return False


def _occupied(path: Path) -> tuple[bool, str | None]:
    """Return whether ``path`` is a non-empty directory, and why it could not be read.

    A directory that cannot be listed, or whose parent cannot be searched, counts as occupied:
    it may hold data. ``stat`` is called directly because ``Path.is_dir`` raises on some
    Python releases and returns False on others when a parent is unreadable.
    """
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except OSError as err:
        return True, str(err.strerror or err)
    if not stat.S_ISDIR(mode):
        return False, None
    try:
        return has_content(path), None
    except OSError as err:
        return True, str(err.strerror or err)


def _misplaced_mongo_files(root: Path) -> tuple[bool, str | None]:
    """Return whether ``root`` holds files beside an absent or empty ``db``, and any read error.

    A ``root`` that cannot be reached, searched, or listed counts: it may be the database itself.
    """
    try:
        mode = root.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except OSError as err:
        # Such as a parent directory this user cannot search: root is not known to be absent.
        return True, str(err.strerror or err)
    if not stat.S_ISDIR(mode):
        return False, None
    if not os.access(root, os.X_OK):
        return True, os.strerror(errno.EACCES)
    database = root / MONGO_DATABASE
    try:
        database.stat()
    except OSError:
        # Absent, or a link that cannot be followed: only an empty root rules out other files.
        pass
    else:
        if _occupied(database)[0]:
            return False, None
    try:
        return has_content(root, frozenset({MONGO_DATABASE})), None
    except OSError as err:
        return True, str(err.strerror or err)


def home_errors(home: Path, label: str, settings: Mapping[str, str]) -> list[str]:
    """Return why Compose cannot keep its data in ``home``, which messages call ``label``."""
    for marker in NATIVE_MARKERS:
        if os.path.lexists(home / marker):
            return [NATIVE_HOME_MESSAGE.format(home=label, marker=marker)]
    if settings.get("MONGO_DATA_PATH"):
        return []
    misplaced, unreadable = _misplaced_mongo_files(home / MONGO_ROOT)
    if not misplaced:
        return []
    root = f"{label}/{MONGO_ROOT}"
    if unreadable is not None:
        return [UNREADABLE_MONGO_MESSAGE.format(root=root, error=unreadable)]
    return [MISPLACED_MONGO_MESSAGE.format(root=root)]


class UnknownDatabaseOwnerError(Exception):
    """A marker of a native instance cannot be inspected, so a database may belong to one."""

    def __init__(self, path: Path, error: str) -> None:
        super().__init__(f"{path}: {error}")
        self.path = path
        self.error = error


def _is_native_database(home: Path) -> bool:
    """Return whether the MongoDB directory of ``home`` belongs to ``qdash server start``.

    The native instance is looked for in ``home`` and, because the directory or one above it may be
    a link, in the home of the directory it resolves to, ``<home>/data/mongo/db``.

    Raises:
        UnknownDatabaseOwnerError: No marker was found, but one could not be looked for.
    """
    database = home / MONGO_ROOT / MONGO_DATABASE
    homes = [home]
    unknown: UnknownDatabaseOwnerError | None = None
    try:
        homes.append(database.resolve(strict=True).parent.parent.parent)
    except (OSError, RuntimeError) as err:
        # pathlib reports a symlink loop as RuntimeError before Python 3.13.
        unknown = UnknownDatabaseOwnerError(database, str(getattr(err, "strerror", None) or err))
    for candidate in homes:
        for marker in NATIVE_MARKERS:
            path = candidate / marker
            try:
                # Not os.path.lexists, which reports a marker it may not look for as absent.
                path.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as err:
                unknown = unknown or UnknownDatabaseOwnerError(path, str(err.strerror or err))
            else:
                return True
    if unknown is not None:
        raise unknown
    return False


def _migration_may_adopt_native_database(project_dir: Path) -> bool:
    """Return whether ``scripts/migrate-layout.sh`` could point Compose at a native database.

    The script rewrites every legacy path in ``.env`` at once, ``MONGO_DATA_PATH`` to the project's
    ``data/mongo/db`` included, so this rules it out for the other directories too.
    """
    if not _occupied(project_dir / MONGO_ROOT / MONGO_DATABASE)[0]:
        return False
    try:
        return _is_native_database(project_dir)
    except UnknownDatabaseOwnerError:
        return True


def _emptied_legacy_path(entry: LegacyDirectory, value: str, project_dir: Path) -> str | None:
    """Return the legacy default that ``value`` names while it is absent or empty, or None."""
    try:
        path = resolve_host_path(value, project_dir)
        legacy = next((old for old in entry.legacy if path == (project_dir / old).resolve()), None)
    except (OSError, RuntimeError):
        # A symlink loop or an unknown ~user, which is no legacy default.
        return None
    return None if _occupied(path)[0] else legacy


def split_database_errors(
    project_dir: Path,
    home: Path,
    env_files: Sequence[Path],
    settings: Mapping[str, str],
    environ: Mapping[str, str],
) -> list[str]:
    """Return a message for each database whose variable names an empty legacy directory.

    That is an error only while a new default holds the data: the one in ``project_dir``, where
    ``scripts/migrate-layout.sh`` moves a directory its variable names, or the one in ``home``.
    A directory that cannot be read counts as holding data, on either side. The database of a
    native instance is not the data that Compose would miss.
    """
    # migrate-layout.sh refuses to run when Compose reads any other env file.
    default_env_file = all(same_file(path, project_dir / ".env") for path in env_files)
    env_file = ".env" if default_env_file else "the env file Compose reads"
    script_helps = default_env_file and not _migration_may_adopt_native_database(project_dir)
    errors: list[str] = []
    for entry in LEGACY_DIRECTORIES:
        name = entry.variables[0]
        value = settings.get(name)
        if name not in DATABASE_VARIABLES or not value:
            continue
        legacy = _emptied_legacy_path(entry, value, project_dir)
        if legacy is None:
            continue
        for base in (project_dir, home):
            occupied, unreadable = _occupied(base / entry.target)
            if not occupied:
                continue
            in_project = same_file(base, project_dir)
            target = f"./{entry.target}" if in_project else str(base / entry.target)
            # The script rewrites only the first legacy path, and only to the project's default.
            migrates = in_project and script_helps and legacy == entry.legacy[0]
            if name in environ:
                remedy = SHELL_REMEDY + (SHELL_MIGRATE_REMEDY if migrates else "")
            else:
                remedy = MIGRATE_REMEDY if migrates else FILE_REMEDY
            remedy = remedy.format(name=name, target=target, env_file=env_file)
            try:
                # A native instance has no PostgreSQL database.
                if name == "MONGO_DATA_PATH" and _is_native_database(base):
                    continue
            except UnknownDatabaseOwnerError as err:
                remedy = UNKNOWN_OWNER_REMEDY.format(
                    name=name, target=target, path=err.path, error=err.error
                )
            state = "already holds data"
            if unreadable is not None:
                state = f"cannot be read ({unreadable}) and may already hold the data"
            errors.append(
                SPLIT_DATABASE_MESSAGE.format(
                    name=name,
                    value=value,
                    configured=f"./{legacy}",
                    target=target,
                    state=state,
                    remedy=remedy,
                )
            )
            break
    return errors


HOME_VARIABLE = "QDASH_HOME"
LAYOUT_VARIABLES = frozenset(
    {HOME_VARIABLE, *(name for entry in LEGACY_DIRECTORIES for name in entry.variables)}
)
UNSUPPORTED_SYNTAX_MESSAGE = (
    "{env_file} line {number}: {problem}, which this check cannot read the way Docker Compose "
    "does, so it cannot tell whether a directory of the layout before data/ is still in use. "
    "Write it as {name}=VALUE on one line."
)


def unsupported_layout_syntax_errors(env_file: Path) -> list[str]:
    """Return a message for each layout variable that an env file sets in a form not parsed here.

    That is a quoted value that spans lines. Other variables may use one:
    :func:`scan_env_entries` skips the lines inside it.
    """
    if not env_file.is_file():
        return []
    text = env_file.read_text(encoding="utf-8").removeprefix("\ufeff")
    return [
        UNSUPPORTED_SYNTAX_MESSAGE.format(
            env_file=env_file,
            number=entry.number,
            problem="its quoted value continues on the next line",
            name=entry.name,
        )
        for entry in scan_env_entries(text)
        if entry.name in LAYOUT_VARIABLES and entry.multiline
    ]


class UnusableHomeError(ValueError):
    """``QDASH_HOME`` names a path that cannot be resolved."""


UNUSABLE_HOME_MESSAGE = (
    "QDASH_HOME={value} cannot be resolved ({error}). Fix the symlink, or set QDASH_HOME in .env "
    "or the shell to the absolute path of a directory."
)


def home_is_elsewhere(project_dir: Path, settings: Mapping[str, str]) -> bool:
    """Return whether ``QDASH_HOME`` roots Compose's default directories outside the project.

    Compose reads ``${QDASH_HOME:-.}``, so an empty value is the project directory too.

    Raises:
        UnusableHomeError: The path cannot be resolved, such as a symlink loop.
    """
    value = settings.get(HOME_VARIABLE)
    if not value:
        return False
    try:
        home = resolve_host_path(value, project_dir)
        home.stat()
    except (OSError, RuntimeError) as err:
        # pathlib reports a symlink loop as RuntimeError before Python 3.13, and so does an
        # unknown ~user. Any other OSError, such as a home not created yet, leaves it usable.
        if isinstance(err, RuntimeError) or err.errno == errno.ELOOP:
            raise UnusableHomeError(UNUSABLE_HOME_MESSAGE.format(value=value, error=err)) from err
    return not same_file(home, project_dir)


def legacy_layout_errors(
    project_dir: Path,
    env_files: Sequence[Path],
    settings: Mapping[str, str],
    environ: Mapping[str, str],
) -> list[str]:
    """Return a message for each way Compose's default data directories would miss or share data.

    That is a legacy directory its new default would shadow, a database variable that still names
    an emptied legacy directory, or a problem :func:`home_errors` finds in the directory that holds
    the defaults. ``environ`` is the shell, which ``settings`` already includes.
    """
    syntax_errors = [
        error for path in env_files for error in unsupported_layout_syntax_errors(path)
    ]
    if syntax_errors:
        return syntax_errors
    try:
        if home_is_elsewhere(project_dir, settings):
            home = resolve_host_path(settings[HOME_VARIABLE], project_dir)
            return [
                *home_errors(home, str(home), settings),
                *split_database_errors(project_dir, home, env_files, settings, environ),
            ]
    except UnusableHomeError as err:
        return [str(err)]
    errors = home_errors(project_dir, ".", settings)
    errors += split_database_errors(project_dir, project_dir, env_files, settings, environ)
    findings: list[str] = []
    example: str | None = None
    for entry in LEGACY_DIRECTORIES:
        if any(settings.get(name) for name in entry.variables):
            continue
        target_occupied, _ = _occupied(project_dir / entry.target)
        if target_occupied:
            continue
        for legacy in entry.legacy:
            occupied, unreadable = _occupied(project_dir / legacy)
            if not occupied:
                continue
            state = f" (cannot be read: {unreadable})" if unreadable is not None else ""
            unset = " and ".join(entry.variables)
            findings.append(f"  ./{legacy}{state} -> ./{entry.target} ({unset} not set)")
            if example is None:
                example = f"{entry.variables[0]}=./{legacy}"
            break
    if findings:
        by_hand = _migration_may_adopt_native_database(project_dir)
        errors.append(
            LEGACY_LAYOUT_MESSAGE.format(
                findings="\n".join(findings),
                move=MOVE_BY_HAND if by_hand else MOVE_BY_SCRIPT,
                example=example,
            )
        )
    return errors


# The published overlays, which deploy/ also holds under these names for a standalone directory.
PUBLISHED_OVERLAYS = {
    f"compose.{backend}.yaml": backend for backend in ("qm", "qibocal-emulator", "tergite-emulator")
}
PLUGIN_PREFIX = "qdash-"
MULTIPLE_BACKENDS_MESSAGE = (
    "The Compose files combine {count} backend overlays ({files}), but a stack supports one: each "
    "overlay replaces the api image and DEFAULT_BACKEND, so only the last one would take effect. "
    "Keep one of them in COMPOSE_FILE or the -f options and remove the others."
)

BUILD_OVERLAY = "deploy/compose.build.yaml"
BUILD_ORDER_MESSAGE = (
    "{build} comes after the backend overlay {overlay}, so its api build would replace the "
    "backend's API image. deploy/compose.build.yaml must precede the backend overlay: put it right "
    "after compose.yaml in COMPOSE_FILE or the -f options."
)


def compose_file_names(settings: Mapping[str, str]) -> list[str]:
    """The files ``COMPOSE_FILE`` names, split as Compose splits it; empty when it is unset."""
    separator = settings.get("COMPOSE_PATH_SEPARATOR") or os.pathsep
    return [name for name in settings.get("COMPOSE_FILE", "").split(separator) if name]


def same_file(path: Path, other: Path) -> bool:
    """Whether both name one file, on a case-insensitive file system and through links too.

    A file that is missing is compared by name, ignoring case.
    """
    try:
        return os.path.samefile(path, other)
    except OSError:
        return os.path.normpath(path).casefold() == os.path.normpath(other).casefold()


def _backend_by_name(path: Path) -> str | None:
    """The backend whose overlay has the name of ``path``, ignoring case."""
    parts = [part.casefold() for part in path.parts[-4:]]
    if parts[-1] in PUBLISHED_OVERLAYS:
        return PUBLISHED_OVERLAYS[parts[-1]]
    match parts:
        case ["plugins", plugin, "deploy", "compose.yaml"] if plugin.startswith(PLUGIN_PREFIX):
            return plugin.removeprefix(PLUGIN_PREFIX)
    return None


def overlay_backend(name: str, project_dir: Path) -> str | None:
    """The backend whose overlay the Compose file ``name`` is, or None for any other file.

    An overlay is ``plugins/qdash-<backend>/deploy/compose.yaml``, or a published overlay under
    its ``compose.<backend>.yaml`` name in any directory. Another name for one of the project's
    overlays, such as a link, counts as that overlay.
    """
    path = Path(os.path.normpath(project_dir.absolute() / name))
    backend = _backend_by_name(path) or _backend_by_name(path.resolve())
    if backend is not None or not path.exists():
        return backend
    known = [
        *project_dir.glob(f"plugins/{PLUGIN_PREFIX}*/deploy/compose.yaml"),
        *(project_dir / "deploy" / overlay for overlay in PUBLISHED_OVERLAYS),
    ]
    return next((_backend_by_name(entry) for entry in known if same_file(path, entry)), None)


def is_build_overlay(name: str, project_dir: Path) -> bool:
    """Whether the Compose file ``name`` is the source-build overlay of the project."""
    return same_file(project_dir.absolute() / name, project_dir.absolute() / BUILD_OVERLAY)


def backend_overlay_errors(project_dir: Path, files: Sequence[str]) -> list[str]:
    """Return a message for each way ``files``, in Compose's order, misuse backend overlays.

    They hold the overlays of more than one backend, or the source build after an overlay. Both
    copies of one backend's overlay are identical, so naming both is harmless.
    """
    errors: list[str] = []
    overlays = [(name, overlay_backend(name, project_dir)) for name in files]
    chosen = [name for name, backend in overlays if backend is not None]
    count = len({backend for _, backend in overlays if backend is not None})
    if count > 1:
        errors.append(MULTIPLE_BACKENDS_MESSAGE.format(count=count, files=", ".join(chosen)))
    if chosen:
        after = files[files.index(chosen[0]) + 1 :]
        late = next((name for name in after if is_build_overlay(name, project_dir)), None)
        if late is not None:
            errors.append(BUILD_ORDER_MESSAGE.format(build=late, overlay=chosen[0]))
    return errors


def backend_yaml_errors(project_dir: Path) -> list[str]:
    """Return a message when the project configures its backends only in the retired file."""
    app = project_dir / "config/app"
    if (app / "backend.yaml").is_file() and not (app / "plugins.yaml").is_file():
        return [BACKEND_YAML_MESSAGE]
    return []


def main(argv: list[str] | None = None) -> int:
    """Exit 1 with a migration hint for each retired setting in effect."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        help="read only this file, in its directory (default: the env files Compose reads here)",
    )
    parser.add_argument("--prebuilt", action="store_true", help="check the standard release images")
    parser.add_argument(
        "-f",
        "--file",
        action="append",
        default=[],
        help="a Compose file the deploy names with -f, which replaces COMPOSE_FILE; repeatable",
    )
    args = parser.parse_args(argv)
    if args.env_file is None:
        project_dir = Path.cwd()
        try:
            env_files = compose_env_files(project_dir, os.environ)
        except MissingEnvFileError as err:
            sys.stderr.write(f"{err}\n")
            return 1
    else:
        # The project directory is where .env sits, even when .env links elsewhere.
        project_dir = args.env_file.parent.resolve()
        env_files = [args.env_file]
    settings = compose_environment(env_files, os.environ)
    errors = backend_yaml_errors(project_dir)
    errors += legacy_tasks_path_errors(project_dir, settings)
    errors += legacy_layout_errors(project_dir, env_files, settings, os.environ)
    files = args.file
    if not files and not args.prebuilt:
        # `mise run deploy-image` names its own file with -f, so Compose ignores COMPOSE_FILE there.
        files = compose_file_names(settings)
    errors += backend_overlay_errors(project_dir, files)
    backend = settings.get("DEFAULT_BACKEND")
    if backend == RETIRED_BACKEND:
        errors.insert(0, MESSAGE)
    elif args.prebuilt and backend == "qubex_emulator":
        errors.insert(
            0,
            "Standard prebuilt images omit qubex_emulator. Keep DEFAULT_BACKEND and build the "
            "emulator from source with ./scripts/deploy.sh (mise run deploy-local).",
        )
    for error in errors:
        sys.stderr.write(error + "\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
