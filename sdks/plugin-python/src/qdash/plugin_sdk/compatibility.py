"""The contract version handshake between QDash and its plugins.

A plugin that pins ``sdk_api_version`` on its ``PluginSpec``, ``BackendManifest`` or
``BaseBackend`` states the ``qdash-plugin-sdk`` contract it was built against. QDash loads
the plugin only when its own :data:`PLUGIN_SDK_API_VERSION` has the same major version and is at
least as new.

The contract version is the ``MAJOR.MINOR.PATCH`` part of the installed ``qdash-plugin-sdk``
package version, which QDash release tags set for every Python package together. A plugin
built against QDash ``v1.11.0`` therefore declares ``"1.11.0"``, and a development build such as
``1.11.0.dev3`` provides contract ``1.11.0``.
"""

from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version
from typing import Final

__all__ = [
    "PLUGIN_SDK_API_VERSION",
    "PluginCompatibilityError",
    "check_sdk_api_compatibility",
    "installed_sdk_api_version",
    "is_sdk_api_compatible",
    "parse_semver",
    "sdk_api_version_from_package_version",
]

DISTRIBUTION_NAME: Final = "qdash-plugin-sdk"
FALLBACK_SDK_API_VERSION: Final = "0.0.0"
"""The contract version when the package metadata is missing or has no release number."""

_SEMVER_PATTERN: Final = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_RELEASE_PREFIX: Final = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?![0-9])")


def sdk_api_version_from_package_version(package_version: str | None) -> str:
    """Return the ``MAJOR.MINOR.PATCH`` contract version of a ``qdash-plugin-sdk`` version.

    Pre-release, post-release, development, and local suffixes are dropped, so
    ``"1.11.0.dev3"`` and ``"1.11.0rc1"`` give ``"1.11.0"``. ``None`` or a version that does not
    start with three release numbers gives :data:`FALLBACK_SDK_API_VERSION`.
    """
    if package_version is None:
        return FALLBACK_SDK_API_VERSION
    match = _RELEASE_PREFIX.match(package_version.strip().removeprefix("v"))
    if match is None:
        return FALLBACK_SDK_API_VERSION
    return ".".join(str(int(part)) for part in match.groups())


def installed_sdk_api_version() -> str:
    """Return the contract version of the installed ``qdash-plugin-sdk`` package.

    Without package metadata, such as when the source tree is imported without installing
    it, this is :data:`FALLBACK_SDK_API_VERSION`.
    """
    try:
        package_version = version(DISTRIBUTION_NAME)
    except PackageNotFoundError:
        package_version = None
    return sdk_api_version_from_package_version(package_version)


PLUGIN_SDK_API_VERSION: Final[str] = installed_sdk_api_version()
"""The plugin contract version this package provides: the ``MAJOR.MINOR.PATCH`` part of the
installed ``qdash-plugin-sdk`` version, or ``"0.0.0"`` without package metadata."""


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
        msg = f"Invalid SDK API version {version!r}: expected 'MAJOR.MINOR.PATCH', such as '1.0.0'"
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
