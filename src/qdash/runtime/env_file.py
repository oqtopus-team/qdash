"""``--env-file`` of ``qdash server start`` and ``qdash worker start``.

The ``qdash`` command never reads a ``.env`` file on its own: one in the current directory
may belong to a Docker Compose deployment (host mount paths, ``MONGO_HOST=mongo``) or to an
unrelated project. ``--env-file`` names the file to read instead. Its variables have the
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


class EnvFileError(ValueError):
    """The file ``--env-file`` names does not exist or cannot be read."""


def load_env_file(path: str, environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Add the variables of the dotenv file ``path`` that ``environ`` does not set yet.

    Returns the names that were added, in file order. A variable without a value
    (``NAME`` alone on a line) is skipped. Raises :class:`EnvFileError` when the file does
    not exist or cannot be read, including when a parent directory cannot be searched.
    """
    env = os.environ if environ is None else environ
    try:
        file = Path(path).expanduser()
        if not file.is_file():
            msg = f"--env-file {path}: no such file"
            raise EnvFileError(msg)
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, RuntimeError) as exc:
        # RuntimeError: expanduser() without a resolvable home directory.
        msg = f"--env-file {path}: cannot be read: {exc}"
        raise EnvFileError(msg) from exc
    added: list[str] = []
    for name, value in _interpolate(_bindings(text, path), env).items():
        if value is None or name in env:
            continue
        env[name] = value
        added.append(name)
    return added


def _bindings(text: str, path: str) -> list[tuple[str, str | None]]:
    """Every assignment of the file, in order, repeated names included.

    Uses ``dotenv.parser`` rather than ``dotenv_values``, whose dictionary keeps only the last
    assignment of a name before references could be expanded against the earlier ones.
    """
    from dotenv.parser import parse_stream

    bindings: list[tuple[str, str | None]] = []
    for binding in parse_stream(io.StringIO(text)):
        if binding.error:
            logger.warning(
                "--env-file %s: skipped a statement it cannot parse at line %s",
                path,
                binding.original.line,
            )
        elif binding.key is not None:
            bindings.append((binding.key, binding.value))
    return bindings


def _interpolate(
    bindings: list[tuple[str, str | None]], environ: Mapping[str, str]
) -> dict[str, str | None]:
    """Expand ``${NAME}`` references in file order; the environment wins over the file.

    ``python-dotenv`` lets earlier file values win over the environment when it expands
    references, which would let a file value leak through a variable the environment sets.
    A later assignment of a name replaces the earlier one after its own references are
    expanded, so it can build on that earlier value.
    """
    from dotenv.variables import parse_variables

    resolved: dict[str, str | None] = {}
    for name, value in bindings:
        if value is None:
            resolved[name] = None
            continue
        scope: dict[str, str | None] = {**resolved, **environ}
        resolved[name] = "".join(atom.resolve(scope) for atom in parse_variables(value))
    return resolved
