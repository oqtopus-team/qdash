"""Remove credentials from text that plugins produce before it is stored or shown."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import quote

from qdash.common.env_registry import is_secret_env

if TYPE_CHECKING:
    from collections.abc import Callable

_REDACTED: Final = "***"
_MAX_LENGTH: Final = 500
# How much of a text is searched for the part that is kept.
_MAX_SCANNED: Final = 16_384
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
# Whitespace runs are possessive: giving them back could only repeat the same scan.
_ASSIGNED = r"(?:\\?[\"']?\s*+[=:]|\\?[\"']\s*+,)\s*+(?:b(?=[\"']))?"
# Skips a value an earlier rule hid as a whole, but not one it hid a part of.
_NOT_HIDDEN = r"(?!\*\*\*(?:[\s\"',;&)\]}]|$))"
# An unquoted value goes on to the next whitespace. When that swallowed another name, as in
# "sig=abc;password: def" or "sig=abc;Bearer def", the value of that name goes too, unless a
# quoted name with a value of its own follows.
_QUOTED_NAME = r"[\"'][^\"']*+[\"']\s*+[=:]"
_AFTER_NAME = r"(?:(?<=[=:])|(?<=bearer)|(?<=basic))"
_REST_OF_VALUE = rf"(?:{_AFTER_NAME}\s*+(?!{_QUOTED_NAME})(?:{_QUOTED}|[^\s\"'])|[^\s\"']++|[\"']|\s++(?=[=:]))*+"
_BARE_VALUE = rf"[^\s\"']{_REST_OF_VALUE}"
# A quote ends a URL only when nothing that could continue the URL follows it, or when it opens
# a value still to be hidden (see _GOES_ON).
_URL_REST = re.compile(r"://((?:[^\s\"']+|(?<!\x00=)[\"'](?=[\w%/+=@&?#.~-]))*)")
_WORD = re.compile(r"[^\s\"']+")
_DOTTED_WORD = re.compile(r"[\w.-]+")
_NAME_END = re.compile(r"[:/@=]")
_OPENING = re.compile(r"[(\[{<,]")
_HOST_START = re.compile(r"[\w\[*]")
_CREDENTIAL_ASSIGNED = re.compile(rf"{_CREDENTIAL_NAME}[=:]", re.IGNORECASE)
_BEFORE_NAME: Final = ":;,&?#([{<|=/@."
# Marks where a value was hidden that may go on, for the rule that hides the rest of it.
_GOES_ON: Final = "\x00"
# Stands for an "@" in a hidden value, so that the userinfo of a URL still ends there.
_HELD_AT: Final = "\x01"
_NAME_AT_END = re.compile(rf"{_CREDENTIAL_NAME}{_ASSIGNED}(\\?[\"'])$", re.IGNORECASE)
_JWT_START = re.compile(r"\beyJ")


def _hide_quoted_credential(match: re.Match[str]) -> str:
    """Hide the quoted value of a credential.

    A value that itself ends with the name of a credential, as in 'password="token="a b"', may
    have been cut at the quote that opens the value of that one, which is then hidden as well.
    """
    name, value = match.groups()
    held = _HELD_AT if "@" in value else ""
    opening = _NAME_AT_END.search(value)
    goes_on = f"{_GOES_ON}={opening[1]}" if opening is not None else ""
    return f"{name}{_REDACTED}{held}{goes_on}"


def _hide_url_secrets(match: re.Match[str]) -> str:
    """Hide the userinfo and the whole query and fragment of a URL.

    A secret in the query may be a name, a value, or neither. The userinfo ends at the last
    "@", so a password may hold "/" or "@"; when a "?" or "#" comes before that, either side
    may be the secret and nothing is kept.
    """
    rest = match[1]
    end_of_user = rest.rfind("@")
    if end_of_user < 0:
        end_of_user = rest.rfind(_HELD_AT)
    query = min((at for at in (rest.find("?"), rest.find("#")) if at >= 0), default=len(rest))
    if query < end_of_user:
        return f"://{_REDACTED}@{_REDACTED}{_going_on(rest) or _GOES_ON}"
    user = f"{_REDACTED}@" if end_of_user >= 0 else ""
    kept = f"://{user}{rest[end_of_user + 1 : query]}"
    if query + 1 >= len(rest):
        return f"{kept}{rest[query:]}"
    return f"{kept}{rest[query]}{_REDACTED}{_going_on(rest)}"


def _going_on(hidden: str) -> str:
    """Marks a hidden text that ends with a name, whose value then follows after a space."""
    return f"{_GOES_ON}=" if hidden.lower().endswith((":", "=", "bearer", "basic")) else ""


def _find_address_user(word: str, end: int) -> tuple[int, int, int] | None:
    """Where the first "name:" of a userinfo in ``word[:end]`` starts, with and without a
    leading "//", and where its password starts; None when there is none.

    The name is at the start of the word, or after "=" or an opening character.
    """
    start = 0
    for mark in _NAME_END.finditer(word, 0, end):
        if mark[0] == ":" and not word.startswith("//", mark.end()):
            slashes = start >= 2 and word.startswith("//", start - 2)
            outer = start - 2 if slashes else start
            if outer == 0 or word[outer - 1] in "=([{<,":
                return outer, start, mark.end()
            opening = _OPENING.search(word, start, mark.start())
            if opening is not None:
                return opening.end(), opening.end(), mark.end()
        start = mark.end()
    return None


def _hide_address_user(match: re.Match[str]) -> str:
    """Hide the userinfo of an address without a scheme, such as "user:pw@host:27017".

    It ends at the last "@" a host can follow, so neither an "@" in the password nor one in the
    path keeps it. In "token:p@ss" or "error:password=p@ss" there may be no userinfo at all:
    the "@" then belongs to a credential, and nothing is kept.
    """
    word = match[0]
    end_of_user = word.rfind("@")
    while end_of_user >= 0 and not _HOST_START.match(word, end_of_user + 1):
        end_of_user = word.rfind("@", 0, end_of_user)
    user = _find_address_user(word, end_of_user) if end_of_user >= 0 else None
    if user is None:
        return word
    start, name, password = user
    hidden = f"{word[:start]}{_REDACTED}@{_REDACTED}{_going_on(word) or _GOES_ON}"
    if word[end_of_user - 1] == "=" or name + 1 == password:
        # What follows the "@" is as likely part of a value, as in "password :p@ss", as a host.
        return hidden
    for credential in _CREDENTIAL_ASSIGNED.finditer(word, name, end_of_user):
        names_value = credential.end() in {password, end_of_user}
        if names_value or word[credential.start() - 1] in _BEFORE_NAME:
            # The value of a credential goes on to the next whitespace, past a quote too.
            return hidden
    return f"{word[:start]}{_REDACTED}@{word[end_of_user + 1 :]}"


def _hide_jwt(match: re.Match[str]) -> str:
    """Hide a JSON Web Token: "eyJ" and at least one more part after a dot."""
    word = match[0]
    token = _JWT_START.search(word, 0, max(word.rstrip(".").rfind("."), 0))
    return word if token is None else f"{word[: token.start()]}{_REDACTED}"


# Applied in order. A rule errs toward hiding too much: a diagnostic that lost a word is still
# useful, a stored credential is not acceptable. Each takes time linear in the text: a pattern
# either consumes what it scanned, or cannot start again inside it.
_RULES: Final[tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...]] = (
    # The whole value of a header that carries credentials, which may hold spaces, quotes, and
    # ";": the string after a quoted name, and otherwise the rest of the line.
    (
        re.compile(
            rf"((?:authorization|cookie)(?=\\?[\"']){_ASSIGNED}){_NOT_HIDDEN}(?:{_QUOTED}|[^\r\n]+)",
            re.IGNORECASE,
        ),
        rf"\g<1>{_REDACTED}",
    ),
    (
        re.compile(r"((?:authorization|cookie)\s*+[=:]\s*+)[^\r\n]+", re.IGNORECASE),
        rf"\g<1>{_REDACTED}",
    ),
    # A quoted credential, which may hold spaces. The rules below work on words, so they would
    # hide its name and the start of its value, and leave the rest without a name.
    (
        re.compile(rf"({_CREDENTIAL_NAME}{_ASSIGNED}){_NOT_HIDDEN}({_QUOTED})", re.IGNORECASE),
        _hide_quoted_credential,
    ),
    # Before an address is hidden, which could take the scheme that announces the token.
    (
        re.compile(rf"\b(Bearer|Basic)\s++{_BARE_VALUE}", re.IGNORECASE),
        rf"\g<1> {_REDACTED}",
    ),
    (_URL_REST, _hide_url_secrets),
    (re.compile(_HELD_AT), ""),
    # Before the rules below, which could take the "@" that shows where the userinfo ends.
    (_WORD, _hide_address_user),
    (re.compile(rf"{_GOES_ON}{_REST_OF_VALUE}", re.IGNORECASE), ""),
    # The parameters of a query without its URL.
    (re.compile(r"([?&;#][\w.%~\[\]-]+=)[^&\s\"'<>#]*"), rf"\g<1>{_REDACTED}"),
    (re.compile(r"\b(?:gh[pousr]_|github_pat_)\w+"), _REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), _REDACTED),
    (
        re.compile(
            rf"({_CREDENTIAL_NAME}{_ASSIGNED}){_NOT_HIDDEN}(?:{_QUOTED}|{_BARE_VALUE})",
            re.IGNORECASE,
        ),
        rf"\g<1>{_REDACTED}",
    ),
    # Last, because it may hide a name the rule above needs.
    (_DOTTED_WORD, _hide_jwt),
)


def _without_secret_variables(text: str) -> str:
    for name, value in os.environ.items():
        if len(value) >= _MIN_SECRET_LENGTH and is_secret_env(name):
            text = text.replace(value, _REDACTED).replace(quote(value, safe=""), _REDACTED)
    return text


def _without_credentials(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def redact_secrets(text: str) -> str:
    """``text`` without URL credentials, auth tokens, or the values of secret variables."""
    return _without_credentials(_without_secret_variables(text))


def safe_text(text: str) -> str:
    """``text`` redacted and short enough to store with a result."""
    text = _without_secret_variables(text)
    shortened = len(text) > _MAX_SCANNED
    if shortened:
        # Only the start is kept anyway. A word cut in two could hold half a credential that
        # no rule recognizes, so the cut is at whitespace.
        text = text[:_MAX_SCANNED]
        text = text[: max(text.rfind(space) for space in " \t\r\n") + 1]
    redacted = _without_credentials(text)
    if len(redacted) >= _MAX_LENGTH + (not shortened):
        redacted = redacted[: _MAX_LENGTH - 1]
        shortened = True
    return f"{redacted}…" if shortened else redacted


def error_diagnostic(error: BaseException) -> str:
    """``error`` as a ``Type: message`` that is safe to store; never raises."""
    try:
        message = str(error)
    except Exception:
        message = "<message unavailable>"
    return safe_text(f"{type(error).__name__}: {message}")
