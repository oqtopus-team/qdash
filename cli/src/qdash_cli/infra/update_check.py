"""qdash-cli releases on PyPI and the on-disk cache of the last update check."""

# No `from __future__ import annotations`: pydantic resolves CachedCheck's fields at runtime.
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from qdash_cli.infra.runtime import RuntimeContext

PYPI_URL = "https://pypi.org/pypi/qdash-cli/json"
CACHE_FILE = "update-check.json"


class CachedCheck(BaseModel):
    """The last check: the newest release found for ``current_version``, if any."""

    model_config = ConfigDict(frozen=True)

    current_version: str
    latest_version: str | None
    checked_at: datetime


def fetch_releases(runtime: "RuntimeContext") -> dict[str, bool] | None:
    """Return each qdash-cli release on PyPI mapped to whether it is yanked, or None."""
    document = runtime.fetch_json(PYPI_URL)
    if not isinstance(document, dict):
        return None
    releases = document.get("releases")
    if not isinstance(releases, dict):
        return None
    result: dict[str, bool] = {}
    for version, files in releases.items():
        if not isinstance(version, str) or not isinstance(files, list) or not files:
            continue
        # A release is yanked when every file of it is.
        result[version] = all(isinstance(f, dict) and f.get("yanked") is True for f in files)
    return result


def _cache_path(runtime: "RuntimeContext") -> Path:
    return runtime.cache_dir / CACHE_FILE


def read_cache(runtime: "RuntimeContext") -> CachedCheck | None:
    """Return the cached check, or None when it is missing or unreadable."""
    try:
        check = CachedCheck.model_validate_json(_cache_path(runtime).read_bytes())
    except (OSError, ValueError):
        return None
    # A timestamp without an offset cannot be compared with the aware clock.
    if check.checked_at.utcoffset() is None:
        return None
    return check


def write_cache(runtime: "RuntimeContext", check: CachedCheck) -> None:
    """Store ``check``; a cache that cannot be written is skipped silently.

    The file is replaced atomically from a private temporary file, so a symlink planted
    at the cache path is replaced rather than written through. A symlinked cache
    directory is not used at all.
    """
    directory = runtime.cache_dir
    try:
        if directory.is_symlink():
            return
        directory.mkdir(parents=True, exist_ok=True)
        # mkstemp creates the file with mode 600 and refuses to follow an existing name.
        handle, name = tempfile.mkstemp(dir=directory, prefix=".update-check-", suffix=".tmp")
    except OSError:
        return
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(check.model_dump_json())
        temporary.replace(_cache_path(runtime))
    except OSError:
        temporary.unlink(missing_ok=True)
