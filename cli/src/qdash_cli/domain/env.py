"""Read and edit ``.env`` files without disturbing their comments and layout.

The parser covers the subset Docker Compose accepts in QDash's ``.env.example``:
``KEY=value`` lines, optional ``export``, single or double quotes, and ``#`` comments.
"""

from __future__ import annotations

import re
import secrets
from collections import ChainMap
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

PLACEHOLDER = "change-me"

_ASSIGNMENT = re.compile(
    r"^(?P<lead>\s*(?:export\s+)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<rest>.*)$"
)
# A commented-out assignment such as "# CONFIG_PATH=./qubex-config".
_COMMENTED = re.compile(r"^\s*#\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)=")
_INTERPOLATION = re.compile(
    r"\$\{(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?-)(?P<default>[^}]*))?\}"
)
# Compose reads \", \\ and \$ as escapes inside double quotes.
_UNESCAPE = re.compile(r'\\(["\\$])')
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The inside of ${...}: a name, optionally followed by a "-" or ":-" default.
_BRACED = re.compile(r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?-)(?P<default>.*))?", re.DOTALL)
_NEEDS_QUOTES = re.compile(r"[\s#'\"$\\]")


def _escaped(text: str, index: int) -> bool:
    """Return whether ``text[index]`` follows an odd number of backslashes."""
    count = 0
    while index - count - 1 >= 0 and text[index - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def _split_value(rest: str) -> tuple[str, str | None]:
    """Return an assignment's right-hand side without its quotes, escapes still in place."""
    text = rest.strip()
    if text[:1] in {'"', "'"}:
        quote = text[0]
        end = text.find(quote, 1)
        while quote == '"' and end > 0 and _escaped(text, end):
            end = text.find(quote, end + 1)
        if end > 0:
            return text[1:end], quote
    # An unquoted value ends at a " #" inline comment.
    comment = re.search(r"\s#", text)
    if comment is not None:
        text = text[: comment.start()]
    return text.strip(), None


def _parse_value(rest: str) -> tuple[str, str | None]:
    """Return the value of an assignment's right-hand side and its quote character."""
    inner, quote = _split_value(rest)
    if quote == '"':
        inner = _UNESCAPE.sub(r"\1", inner)
    return inner, quote


def parse_env(text: str) -> dict[str, str]:
    """Return the assignments of a ``.env`` file; a later assignment wins."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = _ASSIGNMENT.match(line)
        if match is None or line.lstrip().startswith("#"):
            continue
        values[match["key"]] = _parse_value(match["rest"])[0]
    return values


def format_value(value: str, quote: str | None = None) -> str:
    """Render ``value`` for a ``.env`` line, quoting it when it needs quotes."""
    if quote is None and _NEEDS_QUOTES.search(value) is None:
        return value
    if quote == "'" and "'" not in value:
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    if quote == "'":
        # Asked for a literal that single quotes cannot hold: escape $ so Compose keeps it.
        escaped = escaped.replace("$", "\\$")
    return f'"{escaped}"'


def env_quotes(text: str) -> dict[str, str | None]:
    """Return the quote character of each key's effective assignment, or None if unquoted."""
    quotes: dict[str, str | None] = {}
    for line in text.splitlines():
        match = _ASSIGNMENT.match(line)
        if match is None or line.lstrip().startswith("#"):
            continue
        quotes[match["key"]] = _parse_value(match["rest"])[1]
    return quotes


def update_env_text(
    text: str,
    updates: Mapping[str, str],
    quotes: Mapping[str, str | None] | None = None,
) -> str:
    """Set each key in ``updates``, keeping every other line as it is.

    Every active assignment of a key is replaced in place and keeps its quoting, so no
    stale duplicate survives. A key that is only present as a commented-out assignment is
    uncommented there. Any other key is appended.

    ``quotes`` overrides the quoting per key. Pass the quotes a value was read with, from
    :func:`env_quotes`, to keep its meaning: Compose interpolates ``$`` in double-quoted
    and unquoted values but not in single-quoted ones.
    """
    chosen = dict(quotes or {})
    pending = dict(updates)
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = _ASSIGNMENT.match(line)
        if match is None or line.lstrip().startswith("#") or match["key"] not in updates:
            continue
        key = match["key"]
        quote = chosen[key] if key in chosen else _parse_value(match["rest"])[1]
        newline = "\n" if line.endswith("\n") else ""
        lines[index] = f"{match['lead']}{key}={format_value(updates[key], quote)}{newline}"
        pending.pop(key, None)
    for index, line in enumerate(lines):
        match = _COMMENTED.match(line)
        if match is None or match["key"] not in pending:
            continue
        key = match["key"]
        newline = "\n" if line.endswith("\n") else ""
        lines[index] = f"{key}={format_value(pending.pop(key), chosen.get(key))}{newline}"
    if pending:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.extend(
            f"{key}={format_value(value, chosen.get(key))}\n" for key, value in pending.items()
        )
    return "".join(lines)


def expand(value: str, env: Mapping[str, str]) -> str:
    """Expand ``${NAME}``, ``${NAME:-default}``, and ``${NAME-default}`` from ``env``.

    As in Compose, ``:-`` uses the default when NAME is unset or empty, and ``-`` only
    when NAME is unset.
    """

    def substitute(match: re.Match[str]) -> str:
        name = str(match["name"])
        operator = match["op"]
        if operator == ":-" and env.get(name, "") == "":
            return str(match["default"])
        if operator == "-" and name not in env:
            return str(match["default"])
        return env.get(name, "")

    return _INTERPOLATION.sub(substitute, value)


def _closing_brace(value: str, start: int) -> int:
    """Index of the ``}`` that closes the ``{`` before ``start``, or -1.

    Compose counts every brace, so ``${A:-${B}/x}`` and ``${A:-{x}}`` nest.
    """
    depth = 1
    for index in range(start, len(value)):
        if value[index] == "{":
            depth += 1
        elif value[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _interpolate(value: str, lookup: Mapping[str, str], *, double_quoted: bool) -> str:
    """Substitute references in an unquoted or double-quoted value the way Compose does.

    ``$$`` is a literal ``$``; ``${NAME}``, ``${NAME:-default}``, ``${NAME-default}``, and
    the unbraced ``$NAME`` are substituted, a default being substituted in turn. Inside
    double quotes ``\\"``, ``\\\\``, and ``\\$`` are escapes, read in the same pass. Anything
    else, such as a ``$`` before no name, stays as it is.
    """
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        following = value[index + 1 : index + 2]
        if double_quoted and char == "\\" and following in {'"', "\\", "$"}:
            out.append(following)
            index += 2
            continue
        if char != "$":
            out.append(char)
            index += 1
            continue
        if following == "$":
            out.append("$")
            index += 2
            continue
        if following == "{":
            close = _closing_brace(value, index + 2)
            braced = _BRACED.fullmatch(value, index + 2, close) if close >= 0 else None
            if braced is not None:
                name, operator = braced["name"], braced["op"]
                empty = lookup.get(name, "") == ""
                if (operator == ":-" and empty) or (operator == "-" and name not in lookup):
                    out.append(_interpolate(braced["default"], lookup, double_quoted=False))
                else:
                    out.append(lookup.get(name, ""))
                index = close + 1
                continue
        bare = _NAME.match(value, index + 1)
        if bare is not None:
            out.append(lookup.get(bare.group(), ""))
            index = bare.end()
            continue
        out.append("$")
        index += 1
    return "".join(out)


def resolve_env(text: str, environ: Mapping[str, str]) -> dict[str, str]:
    """Return the assignments of a ``.env`` file with their references resolved.

    This follows Compose's reading of ``.env``, checked against ``docker compose config``:
    ``$NAME``, ``${NAME}``, and the ``-`` and ``:-`` defaults are substituted, ``$$`` is a
    literal ``$``, and a single-quoted value is taken literally. A reference reads the
    shell environment ``environ`` first, then the assignments above it in the file. A later
    assignment wins, as in :func:`parse_env`.
    """
    resolved: dict[str, str] = {}
    lookup = ChainMap(dict(environ), resolved)
    for line in text.splitlines():
        match = _ASSIGNMENT.match(line)
        if match is None or line.lstrip().startswith("#"):
            continue
        value, quote = _split_value(match["rest"])
        resolved[match["key"]] = (
            value if quote == "'" else _interpolate(value, lookup, double_quoted=quote == '"')
        )
    return resolved


def literal_quote(value: str) -> str | None:
    """Return the quote that keeps a resolved value literal when written to ``.env``.

    Compose interpolates ``$`` in unquoted and double-quoted values, so a value holding a
    ``$`` is written single-quoted, or double-quoted with an escaped ``$`` when it also holds a
    single quote (see :func:`format_value`). None lets :func:`format_value` choose.
    """
    return "'" if "$" in value else None


def generate_secret(nbytes: int = 24) -> str:
    """Return a URL-safe random secret that needs no quoting in ``.env`` or URLs."""
    return secrets.token_urlsafe(nbytes)


def placeholder_keys(env: Mapping[str, str]) -> list[str]:
    """Return the keys whose value is still the ``change-me`` placeholder."""
    return sorted(key for key, value in env.items() if PLACEHOLDER in value)


def parse_port(value: str) -> int | None:
    """Return ``value`` as a TCP port, or None when it is not an integer in 1..65535."""
    text = value.strip()
    # isdigit() alone accepts characters such as "²" that int() rejects.
    if not (text.isascii() and text.isdigit()):
        return None
    port = int(text)
    return port if 1 <= port <= 65535 else None


def compose_profiles(env: Mapping[str, str]) -> list[str]:
    """Return the profiles enabled by ``COMPOSE_PROFILES``."""
    return [name.strip() for name in env.get("COMPOSE_PROFILES", "").split(",") if name.strip()]
