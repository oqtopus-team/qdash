"""Whether a newer qdash-cli is on PyPI, cached for a day so commands stay fast."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from qdash_cli.domain.models import UpdateCheckResult
from qdash_cli.domain.versions import is_newer, newest_release
from qdash_cli.infra.update_check import CachedCheck, fetch_releases, read_cache, write_cache

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash_cli.infra.runtime import RuntimeContext

CACHE_TTL = timedelta(hours=24)
# A source checkout without package metadata reports this; it has nothing to update.
UNKNOWN_VERSION = "0.0.0"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def update_check_disabled(environ: Mapping[str, str]) -> bool:
    """Whether the environment opts out of the automatic check: QDASH_NO_UPDATE_CHECK or CI."""
    if environ.get("QDASH_NO_UPDATE_CHECK", "").strip().lower() in _TRUTHY:
        return True
    return bool(environ.get("CI", "").strip())


def _result(current: str, latest: str | None, source: str, check: CachedCheck) -> UpdateCheckResult:
    return UpdateCheckResult(
        current_version=current,
        latest_version=latest,
        update_available=latest is not None and is_newer(latest, current),
        source=source,
        checked_at=check.checked_at,
    )


def check_for_update(
    runtime: RuntimeContext, current: str, *, use_cache: bool = True
) -> UpdateCheckResult:
    """Return the newest qdash-cli release for ``current``; never raises on network trouble.

    A check younger than 24 hours is reused when ``use_cache`` is set. A failed lookup is
    cached too, so an offline host does not wait on PyPI at every command.
    """
    now = runtime.now()
    if use_cache:
        cached = read_cache(runtime)
        if (
            cached is not None
            and cached.current_version == current
            and timedelta(0) <= now - cached.checked_at < CACHE_TTL
        ):
            return _result(current, cached.latest_version, "cache", cached)
    releases = fetch_releases(runtime)
    latest = None if releases is None else newest_release(current, releases)
    check = CachedCheck(current_version=current, latest_version=latest, checked_at=now)
    write_cache(runtime, check)
    if releases is None:
        return UpdateCheckResult(
            current_version=current,
            latest_version=None,
            update_available=False,
            source="unavailable",
            checked_at=now,
        )
    return _result(current, latest, "pypi", check)


def remember_installed(runtime: RuntimeContext, version: str) -> None:
    """Record that ``version`` is now installed and current, so no notice follows."""
    write_cache(
        runtime,
        CachedCheck(current_version=version, latest_version=version, checked_at=runtime.now()),
    )
