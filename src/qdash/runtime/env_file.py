"""``--env-file`` of ``qdash server start`` and ``qdash worker start``.

The ``qdash`` command never reads a ``.env`` file on its own: one in the current directory
may belong to a Docker Compose deployment (host mount paths, ``MONGO_HOST=mongo``) or to an
unrelated project. ``--env-file`` names the file to read instead. Its variables have the
lowest precedence: a variable already in the environment, even an empty one, keeps its
value, as with Docker Compose. ``${NAME}`` and ``${NAME:-default}`` references are expanded
with the same precedence: a value from the environment wins over one the file sets earlier,
so a reference never sees a file value the environment overrides.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping


class EnvFileError(ValueError):
    """The file ``--env-file`` names does not exist or cannot be read."""


def load_env_file(path: str, environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Add the variables of the dotenv file ``path`` that ``environ`` does not set yet.

    Returns the names that were added, in file order. A variable without a value
    (``NAME`` alone on a line) is skipped. Raises :class:`EnvFileError` when the file does
    not exist or cannot be read, including when a parent directory cannot be searched.
    """
    env = os.environ if environ is None else environ
    from dotenv import dotenv_values

    try:
        file = Path(path).expanduser()
        if not file.is_file():
            msg = f"--env-file {path}: no such file"
            raise EnvFileError(msg)
        raw = dotenv_values(file, interpolate=False)
    except (OSError, UnicodeDecodeError, RuntimeError) as exc:
        # RuntimeError: expanduser() without a resolvable home directory.
        msg = f"--env-file {path}: cannot be read: {exc}"
        raise EnvFileError(msg) from exc
    added: list[str] = []
    for name, value in _interpolate(raw, env).items():
        if value is None or name in env:
            continue
        env[name] = value
        added.append(name)
    return added


def _interpolate(
    raw: Mapping[str, str | None], environ: Mapping[str, str]
) -> dict[str, str | None]:
    """Expand ``${NAME}`` references in file order; the environment wins over the file.

    ``python-dotenv`` lets earlier file values win over the environment when it expands
    references, which would let a file value leak through a variable the environment sets.
    """
    from dotenv.variables import parse_variables

    resolved: dict[str, str | None] = {}
    for name, value in raw.items():
        if value is None:
            resolved[name] = None
            continue
        scope: dict[str, str | None] = {**resolved, **environ}
        resolved[name] = "".join(atom.resolve(scope) for atom in parse_variables(value))
    return resolved
