"""PEP 440 release selection for update checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version

if TYPE_CHECKING:
    from collections.abc import Mapping


def parse_version(text: str) -> Version | None:
    """Return ``text`` as a PEP 440 version, or None when it is not one."""
    try:
        return Version(text)
    except InvalidVersion:
        return None


def newest_release(current: str, releases: Mapping[str, bool]) -> str | None:
    """Return the newest release newer than ``current``, or None.

    ``releases`` maps each version to whether it is yanked. A stable ``current`` only
    moves to stable releases; a pre-release ``current`` also moves to newer pre-releases.
    Yanked, development, and unparsable versions never count.
    """
    base = parse_version(current)
    if base is None:
        return None
    allow_pre = base.is_prerelease
    best: Version | None = None
    for text, yanked in releases.items():
        version = parse_version(text)
        if version is None or yanked or version.is_devrelease:
            continue
        if version.is_prerelease and not allow_pre:
            continue
        if version > base and (best is None or version > best):
            best = version
    return None if best is None else str(best)


def is_newer(candidate: str, current: str) -> bool:
    """Return whether ``candidate`` is a newer PEP 440 version than ``current``."""
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and old is not None and new > old
