"""``--env-file`` of ``qdash server start`` and ``qdash worker start``, and ``<home>/.env``.

The ``qdash`` command never reads the ``.env`` of the current directory: it may belong to a
Docker Compose deployment (host mount paths, ``MONGO_HOST=mongo``) or to an unrelated project.
``--env-file`` names the file to read instead. Without it, a managed persistent instance reads
the settings file ``qdash server init`` writes into its home, ``<home>/.env``, when that file
exists (:func:`load_instance_env_file`); ``--no-env-file`` turns that off. The current
directory counts only when ``--home`` or ``QDASH_HOME`` names it as the home. Its variables have the
lowest precedence: a variable already in the environment, even an empty one, keeps its
value, as with Docker Compose. ``${NAME}`` and ``${NAME:-default}`` references are expanded
with the same precedence: a value from the environment wins over one the file sets earlier,
so a reference never sees a file value the environment overrides. Assignments are expanded in
file order, so ``NAME=${NAME}/more`` extends the value an earlier line gave ``NAME``.
"""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping

logger = logging.getLogger(__name__)

API_PORT_ENV = "API_PORT"
PUBLIC_PORT_ENV = "QDASH_PORT"
"""The port browsers open, shared by Docker Compose (Caddy) and a managed local instance.

It wins over the legacy ``UI_PORT`` (Compose) and ``API_PORT`` (``qdash server start``)."""


INSTANCE_ENV_FILE_NAME = ".env"
"""The settings file of a managed instance in its home, as ``qdash server init`` writes it.

The same name as the ``.env`` of a Docker Compose project, which keeps ``.env`` and ``config.d/``
in the same places. Only the one in the home is read, by this process: the services run in
``<home>/run`` (:mod:`qdash.runtime.supervisor`), so none of them finds it on its own."""


class EnvFileError(ValueError):
    """The file ``--env-file`` names does not exist or cannot be read."""


def _fold_api_port(env: MutableMapping[str, str]) -> None:
    """Leave ``API_PORT`` as the only spelling; it wins over the others unless it is blank."""
    names = sorted(name for name in env if name.upper() == API_PORT_ENV)
    if names in ([], [API_PORT_ENV]):
        return
    # Upper case sorts first.
    value = next((env[name] for name in names if env[name].strip()), "")
    for name in names:
        del env[name]
    env[API_PORT_ENV] = value


def normalize_api_port(env: MutableMapping[str, str]) -> None:
    """Rewrite ``env`` so that every reader finds the same API port under ``API_PORT``.

    :class:`qdash.config.Settings` matches names in any case, takes the last of several
    spellings, and rejects a blank value, while the runtime and Compose read ``API_PORT`` and
    take a blank one as unset. This leaves one non-blank ``API_PORT``, or none.
    """
    _fold_api_port(env)
    if not env.get(API_PORT_ENV, "unset").strip():
        del env[API_PORT_ENV]


def load_env_file(
    path: str,
    environ: MutableMapping[str, str] | None = None,
    *,
    strict: bool = False,
    label: str = "--env-file",
) -> list[str]:
    """Add the variables of the dotenv file ``path`` that ``environ`` does not set yet.

    Returns the names that were added, in file order. A variable without a value
    (``NAME`` alone on a line) is skipped. Raises :class:`EnvFileError` when the file does
    not exist or cannot be read, including when a parent directory cannot be searched, and,
    with ``strict``, when a statement cannot be parsed; otherwise that statement is skipped
    with a warning. ``label`` names the file in the messages.
    """
    env = os.environ if environ is None else environ
    try:
        file = Path(path).expanduser()
        if not file.is_file():
            kind = "is a directory" if file.is_dir() else "no such file"
            msg = f"{label} {path}: {kind}"
            raise EnvFileError(msg)
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, RuntimeError) as exc:
        # RuntimeError: expanduser() without a resolvable home directory.
        msg = f"{label} {path}: cannot be read: {exc}"
        raise EnvFileError(msg) from exc
    # First, so that no spelling of API_PORT in the file wins over the environment's, neither
    # as a variable nor in a reference.
    _fold_api_port(env)
    resolved = _interpolate(_bindings(text, path, strict=strict, label=label), env)
    values = {name: value for name, value in resolved.items() if value is not None}
    _fold_api_port(values)
    added: list[str] = []
    for name, value in values.items():
        if name in env:
            continue
        env[name] = value
        added.append(name)
    return added


def _bindings(
    text: str, path: str, *, strict: bool = False, label: str = "--env-file"
) -> list[tuple[str, str | None]]:
    """Every assignment of the file, in order, repeated names included.

    Uses ``dotenv.parser`` rather than ``dotenv_values``, whose dictionary keeps only the last
    assignment of a name before references could be expanded against the earlier ones. A
    statement that cannot be parsed, or that no environment can hold (a name with ``=`` or a NUL
    character, or a value with a NUL character), raises :class:`EnvFileError` with ``strict``;
    otherwise it is skipped with a warning.
    """
    from dotenv.parser import parse_stream

    bindings: list[tuple[str, str | None]] = []
    for binding in parse_stream(io.StringIO(text)):
        line = binding.original.line
        problem: str | None = None
        if binding.error:
            problem = "cannot parse the statement"
        elif binding.key is not None and ("=" in binding.key or "\0" in binding.key):
            problem = "the variable name holds '=' or a NUL character"
        elif binding.value is not None and "\0" in binding.value:
            problem = "the value holds a NUL character"
        if problem is None:
            if binding.key is not None:
                bindings.append((binding.key, binding.value))
            continue
        if strict:
            msg = f"{label} {path}: {problem} at line {line}"
            raise EnvFileError(msg)
        logger.warning("%s %s: skipped a statement at line %s: %s", label, path, line, problem)
    return bindings


def instance_env_file(home: Path) -> Path:
    """``<home>/.env``, the settings file a managed persistent instance reads by default."""
    return home / INSTANCE_ENV_FILE_NAME


def load_instance_env_file(
    home: Path, environ: MutableMapping[str, str] | None = None
) -> tuple[Path, list[str]] | None:
    """Load ``<home>/.env`` as ``--env-file`` would, when it exists; None when it does not.

    Returns the file and the names it added. Only the instance home is looked at, never the
    current directory. A missing file is skipped, so an instance needs no settings file, but one
    that exists and cannot be used (a directory, unreadable, or with a statement that does not
    parse) raises :class:`EnvFileError` instead of being ignored.
    """
    path = instance_env_file(home)
    try:
        present = os.path.lexists(path)
    except (OSError, ValueError):
        present = False
    if not present:
        return None
    try:
        added = load_env_file(str(path), environ, strict=True, label="settings file")
    except EnvFileError as exc:
        msg = f"{exc}; fix it, or pass --no-env-file to skip it"
        raise EnvFileError(msg) from exc
    return path, added


def _interpolate(
    bindings: list[tuple[str, str | None]], environ: Mapping[str, str]
) -> dict[str, str | None]:
    """Expand ``${NAME}`` references in file order; the environment wins over the file.

    ``python-dotenv`` lets earlier file values win over the environment when it expands
    references, which would let a file value leak through a variable the environment sets.
    A later assignment of a name replaces the earlier one after its own references are
    expanded, so it can build on that earlier value. A reference to ``API_PORT`` in any case
    gives the one value :func:`load_env_file` keeps; ``environ`` holds only that spelling.
    """
    from dotenv.variables import Variable, parse_variables

    resolved: dict[str, str | None] = {}
    for name, value in bindings:
        if value is None:
            resolved[name] = None
            continue
        scope: dict[str, str | None] = {**resolved, **environ}
        ports = {
            key: port
            for key, port in scope.items()
            if port is not None and key.upper() == API_PORT_ENV
        }
        _fold_api_port(ports)
        port = environ.get(API_PORT_ENV, ports.get(API_PORT_ENV))
        atoms = list(parse_variables(value))
        if port is not None:
            scope |= {
                atom.name: port
                for atom in atoms
                if isinstance(atom, Variable) and atom.name.upper() == API_PORT_ENV
            }
        resolved[name] = "".join(atom.resolve(scope) for atom in atoms)
    return resolved
