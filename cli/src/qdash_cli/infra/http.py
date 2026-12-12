"""Small, failure-tolerant HTTPS requests for update checks and release discovery."""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO, TYPE_CHECKING, TypeVar
from urllib.parse import urlparse

from qdash_cli import __version__

_Method = TypeVar("_Method")

if TYPE_CHECKING:
    from typing_extensions import override
else:
    # typing.override is 3.12+; the decorator only informs type checkers.
    def override(method: _Method) -> _Method:
        return method


# PyPI's and GitHub's documents are far smaller; this caps a misbehaving server.
_MAX_BYTES = 8 * 1024 * 1024


class HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to HTTPS URLs, so a lookup is never downgraded to plain HTTP."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Refuse a redirect to any scheme but https."""
        if urlparse(newurl).scheme != "https":
            raise urllib.error.URLError("refusing non-HTTPS redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_bytes(url: str, accept: str, timeout: float) -> bytes | None:
    """Return the body at the HTTPS ``url``, or None on any failure or an oversized body."""
    if not url.startswith("https://"):
        return None
    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        url,
        headers={"User-Agent": f"qdash-cli/{__version__}", "Accept": accept},
    )
    try:
        opener = urllib.request.build_opener(HttpsOnlyRedirects())
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            body: object = response.read(_MAX_BYTES + 1)
    # HTTPException covers protocol failures such as IncompleteRead, which are not OSErrors.
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None
    if not isinstance(body, bytes) or len(body) > _MAX_BYTES:
        return None
    return body


def fetch_json(url: str, timeout: float = 2.0) -> object | None:
    """Return the JSON document at ``url``, or None on any network or parse failure."""
    body = _fetch_bytes(url, "application/json", timeout)
    if body is None:
        return None
    try:
        document: object = json.loads(body)
    except ValueError:
        return None
    return document


def fetch_text(url: str, timeout: float = 5.0) -> str | None:
    """Return the UTF-8 text at ``url``, or None on any network or decoding failure."""
    body = _fetch_bytes(url, "text/plain, */*", timeout)
    if body is None:
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def default_cache_dir() -> Path:
    """Return ``$XDG_CACHE_HOME/qdash``, or ``~/.cache/qdash``."""
    base = os.environ.get("XDG_CACHE_HOME", "")
    # The XDG spec ignores relative paths.
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".cache"
    return root / "qdash"
