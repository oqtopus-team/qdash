"""The contract version handshake between QDash and its plugins.

A plugin states the ``qdash-plugin-sdk`` contract it was built against once, as the required
``sdk_api_version`` of its ``PluginSpec``; a ``BackendManifest`` or ``BaseBackend`` registered
without a spec may pin its own. QDash loads
the plugin only when its own :data:`PLUGIN_SDK_API_VERSION` has the same major version and is at
least as new. The contract version changes only when the plugin contract does, so it is
independent of the package version that release tags set: a QDash update that leaves the
contract unchanged keeps loading the plugins built for it.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "PLUGIN_SDK_API_VERSION",
    "PluginCompatibilityError",
    "check_sdk_api_compatibility",
    "is_sdk_api_compatible",
    "parse_semver",
]

PLUGIN_SDK_API_VERSION: Final[str] = "1.0.0"
"""The ``MAJOR.MINOR.PATCH`` version of the plugin contract this package defines."""

_SEMVER_PATTERN: Final = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class PluginCompatibilityError(ValueError):
    """A plugin declares an invalid ``sdk_api_version`` or one this QDash cannot honor."""


def parse_semver(version: str) -> tuple[int, int, int]:
    """Return ``(major, minor, patch)`` of a strict ``MAJOR.MINOR.PATCH`` version.

    Each part is a non-negative decimal integer without leading zeros. Prerelease and
    build suffixes, surrounding whitespace, and other part counts are rejected.

    Raises:
        PluginCompatibilityError: ``version`` is not a string in that form.
    """
    try:
        match = _SEMVER_PATTERN.fullmatch(version)
    except TypeError:
        match = None
    if match is None:
        msg = "Invalid SDK API version: expected 'MAJOR.MINOR.PATCH', such as '1.0.0'"
        raise PluginCompatibilityError(msg)
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def is_sdk_api_compatible(required: str, *, current: str = PLUGIN_SDK_API_VERSION) -> bool:
    """Whether a plugin that requires contract ``required`` runs on contract ``current``.

    The major versions must match, and ``current`` must be at least ``required``.

    Raises:
        PluginCompatibilityError: Either version is malformed.
    """
    req_major, req_minor, req_patch = parse_semver(required)
    cur_major, cur_minor, cur_patch = parse_semver(current)
    return req_major == cur_major and (req_minor, req_patch) <= (cur_minor, cur_patch)


def check_sdk_api_compatibility(
    required: str | None, *, plugin_name: str, current: str = PLUGIN_SDK_API_VERSION
) -> None:
    """Raise unless plugin ``plugin_name``, requiring contract ``required``, runs on ``current``.

    A plugin that declares no version (``None``) is accepted.

    Raises:
        PluginCompatibilityError: ``required`` is malformed or incompatible with ``current``.
    """
    if required is None:
        return
    if not is_sdk_api_compatible(required, current=current):
        msg = (
            f"Plugin {plugin_name!r} requires qdash-plugin-sdk API {required}, but this "
            f"QDash provides API {current}; install a plugin release built for API "
            f"{parse_semver(current)[0]}.x"
        )
        raise PluginCompatibilityError(msg)
