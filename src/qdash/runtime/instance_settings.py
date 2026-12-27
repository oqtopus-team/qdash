"""The default port of an instance, and the checks of the settings saved in its ``.env``.

``qdash server init`` writes these settings and ``qdash.runtime.named_instances`` reads them back,
so both apply the same checks.
"""

from __future__ import annotations

import re

DEFAULT_PORT = 5714

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_MAX_PORT_DIGITS = 5


class InitError(ValueError):
    """An option of ``qdash server init`` that cannot be used; the message is for the user."""


def parse_port(raw: str) -> int:
    """``raw`` as a port between 1 and 65535; raise :class:`InitError` otherwise."""
    text = raw.strip()
    valid = (
        text.isascii()
        and text.isdecimal()
        and len(text) <= _MAX_PORT_DIGITS
        and 0 < int(text) < 65536
    )
    if not valid:
        shown = raw if len(raw) <= 20 else f"{raw[:20]}..."
        msg = f"--port must be a port between 1 and 65535, not {shown!r}"
        raise InitError(msg)
    return int(text)


def parse_name(flag: str, raw: str) -> str:
    """``raw`` as a backend or environment name: a letter, then letters, digits, _ or -."""
    text = raw.strip()
    if not _NAME.match(text):
        msg = f"{flag} must start with a letter and hold only letters, digits, _ and -"
        raise InitError(msg)
    return text
