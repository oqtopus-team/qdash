"""Read and edit ``.env`` files without disturbing their comments and layout.

The parser covers the subset Docker Compose accepts in QDash's ``.env.example``:
``KEY=value`` lines, optional ``export``, single or double quotes, and ``#`` comments.
"""

from __future__ import annotations

import re
import secrets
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
_UNESCAPE = re.compile(r'\\(["\\])')
_NEEDS_QUOTES = re.compile(r"[\s#'\"$\\]")


def _escaped(text: str, index: int) -> bool:
    """Return whether ``text[index]`` follows an odd number of backslashes."""
    count = 0
    while index - count - 1 >= 0 and text[index - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def _parse_value(rest: str) -> tuple[str, str | None]:
    """Return the value of an assignment's right-hand side and its quote character."""
    text = rest.strip()
    if text[:1] in {'"', "'"}:
        quote = text[0]
        end = text.find(quote, 1)
        while quote == '"' and end > 0 and _escaped(text, end):
            end = text.find(quote, end + 1)
        if end > 0:
            inner = text[1:end]
            if quote == '"':
                inner = _UNESCAPE.sub(r"\1", inner)
            return inner, quote
    # An unquoted value ends at a " #" inline comment.
    comment = re.search(r"\s#", text)
    if comment is not None:
        text = text[: comment.start()]
    return text.strip(), None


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
