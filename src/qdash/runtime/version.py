"""The version of the installed QDash distribution."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

DISTRIBUTION = "qdash-app"


def qdash_version() -> str:
    """The installed version of the ``qdash-app`` distribution, or ``unknown``."""
    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"
