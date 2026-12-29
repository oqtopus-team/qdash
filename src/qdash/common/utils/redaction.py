"""Remove credentials from text that plugins produce before it is stored or shown."""

from __future__ import annotations

import os
import re
from typing import Final
from urllib.parse import quote

from qdash.common.env_registry import is_secret_env

_REDACTED: Final = "***"
_MAX_LENGTH: Final = 500
# A shorter secret would blank unrelated text that happens to contain it.
_MIN_SECRET_LENGTH: Final = 8

_CREDENTIAL_NAME = (
    r"(?<![\w-])(?:[\w-]*(?:password|passwd|passphrase|pwd|secret|token|signature|credentials?"
    r"|(?:api|access|private|account)[_-]?key(?:[_-]?id)?)|(?:[\w-]*[_-])?sig)"
)
# A quoted value up to its closing quote, or to the end when that is missing. An escaped quote
# belongs to the value, also in JSON that is itself embedded in a JSON string.
_QUOTED = "|".join(
    rf"\\{quote_}(?:\\\\\\{quote_}|\\[^{quote_}]|[^{quote_}\\])*(?:\\{quote_})?"
    rf"|{quote_}(?:\\[\s\S]|[^{quote_}\\])*{quote_}?"
    for quote_ in ('"', "'")
)
_ASSIGNED = r"(?:\\?[\"']?\s*[=:]|\\?[\"']\s*,)\s*(?:b(?=[\"']))?"
# A quote ends a URL only when nothing that could continue the URL follows it.
_URL_CHAR = r"(?:[^\s\"']|[\"'](?=[\w%/+=@&?#.~-]))"

# Applied in order. A pattern errs toward hiding too much: a diagnostic that lost a word is
# still useful, a stored credential is not acceptable.
_RULES: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    # The whole value of a header that carries credentials, which may hold spaces, quotes, and
    # ";": the string after a quoted name, and otherwise the rest of the line.
    (
        re.compile(
            rf"((?:authorization|cookie)(?=\\?[\"']){_ASSIGNED})(?!\s*\*\*\*)(?:{_QUOTED}|[^\r\n]+)",
            re.IGNORECASE,
        ),
        rf"\g<1>{_REDACTED}",
    ),
    (
        re.compile(r"((?:authorization|cookie)\s*[=:]\s*)[^\r\n]+", re.IGNORECASE),
        rf"\g<1>{_REDACTED}",
    ),
    # The userinfo of a URL, up to the last "@" so a password may hold "/" or "@".
    (re.compile(rf"://{_URL_CHAR}*@"), f"://{_REDACTED}@"),
    # The whole query and fragment of a URL: a secret may be a name, a value, or neither.
    (re.compile(rf"(://(?:(?![?#]){_URL_CHAR})*[?#]){_URL_CHAR}+"), rf"\g<1>{_REDACTED}"),
    # The userinfo of an address without a scheme, such as "user:pw@host:27017".
    (
        re.compile(r"(?<![^\s\"'(\[{<=,])(?://)?[^\s:/@\"'=]+:(?!//)[^\s\"'@]+@(?=[\w\[])"),
        f"{_REDACTED}@",
    ),
    # The parameters of a query without its URL.
    (re.compile(r"([?&;#][\w.%~\[\]-]+=)[^&\s\"'<>#]*"), rf"\g<1>{_REDACTED}"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), rf"\g<1> {_REDACTED}"),
    (re.compile(r"\b(?:gh[pousr]_|github_pat_)\w+"), _REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), _REDACTED),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"), _REDACTED),
    (
        re.compile(
            rf"({_CREDENTIAL_NAME}{_ASSIGNED})(?!\s*\*\*\*)(?:{_QUOTED}|[^\s\"']\S*)",
            re.IGNORECASE,
        ),
        rf"\g<1>{_REDACTED}",
    ),
)


def redact_secrets(text: str) -> str:
    """``text`` without URL credentials, auth tokens, or the values of secret variables."""
    for name, value in os.environ.items():
        if len(value) >= _MIN_SECRET_LENGTH and is_secret_env(name):
            text = text.replace(value, _REDACTED).replace(quote(value, safe=""), _REDACTED)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def safe_text(text: str) -> str:
    """``text`` redacted and short enough to store with a result."""
    redacted = redact_secrets(text)
    return redacted if len(redacted) <= _MAX_LENGTH else f"{redacted[: _MAX_LENGTH - 1]}…"


def error_diagnostic(error: BaseException) -> str:
    """``error`` as a ``Type: message`` that is safe to store; never raises."""
    try:
        message = str(error)
    except Exception:
        message = "<message unavailable>"
    return safe_text(f"{type(error).__name__}: {message}")
