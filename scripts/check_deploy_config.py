#!/usr/bin/env python3
"""Refuse a deploy whose effective ``DEFAULT_BACKEND`` is the retired ``fake`` backend.

The value is resolved the way Docker Compose resolves it: a variable set in the shell wins over
``.env``, even when it is empty, and ``.env`` values are read with Compose's quoting, comment,
and ``${VAR}`` interpolation rules. Stdlib only, so the Taskfile can call it with any
``python3`` before ``uv`` syncs anything, and without Docker.
"""

from __future__ import annotations

import argparse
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


def effective_backend(env_file: Path, environ: Mapping[str, str]) -> str | None:
    """Return ``DEFAULT_BACKEND`` as Compose sees it, or None when it is not set anywhere."""
    if "DEFAULT_BACKEND" in environ:
        return environ["DEFAULT_BACKEND"]
    if not env_file.is_file():
        return None
    return read_env_file(env_file.read_text(encoding="utf-8"), environ).get("DEFAULT_BACKEND")


def main(argv: list[str] | None = None) -> int:
    """Exit 1 with a migration hint when the effective backend is ``fake``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args(argv)
    if effective_backend(args.env_file, os.environ) == RETIRED_BACKEND:
        sys.stderr.write(MESSAGE + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
