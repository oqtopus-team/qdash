"""Describe plugin failures without quoting the values they were handed.

A plugin's ``plugins.yaml`` config can hold webhook URLs and tokens, and the message of an
exception that a plugin, a config schema, or a library raises can quote it. Plugin failures
reach logs, ``doctor`` output, and the ``/plugins`` API, so QDash never shows such a message:
:func:`describe_error` passes through the messages of QDash's own plugin errors, which name
plugins, targets, and settings but no values, and reduces any other exception to its type and
the place it was raised.

This module is imported by the API and the worker, so it depends on nothing but the plugin
SDK and the deployment configuration.
"""

from __future__ import annotations

import traceback
from pathlib import Path

from qdash.common.config.loader import PluginsConfigError
from qdash.plugin_sdk import PluginCompatibilityError

__all__ = [
    "PluginConfigError",
    "PluginError",
    "PluginImportError",
    "PluginTargetError",
    "describe_error",
]


class PluginError(Exception):
    """An error QDash raises about a plugin; its message names things but quotes no values."""


class PluginConfigError(PluginError, ValueError):
    """A plugin's ``plugins.yaml`` config does not validate into its ``config_schema``."""


class PluginImportError(PluginError, ImportError):
    """A plugin's spec or target cannot be imported or built."""


class PluginTargetError(PluginError, TypeError):
    """A target a plugin names is not what its spec requires."""


# Exceptions whose messages are built from identifiers and versions only.
_SAFE_ERRORS: tuple[type[BaseException], ...] = (
    PluginError,
    PluginCompatibilityError,
    PluginsConfigError,
)


def _raise_site(error: BaseException) -> str:
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return ""
    frame = frames[-1]
    return f" at {Path(frame.filename).name}:{frame.lineno} in {frame.name}"


def describe_error(error: BaseException) -> str:
    """Describe ``error`` for logs and reports without quoting values it may carry.

    QDash's plugin errors keep their message. A missing module is named. Any other exception
    is described by its type and the innermost frame that raised it; its message, which may
    quote a secret from the plugin's config, is withheld.
    """
    if isinstance(error, _SAFE_ERRORS):
        return f"{type(error).__name__}: {error}"
    if isinstance(error, ModuleNotFoundError) and error.name is not None:
        return f"ModuleNotFoundError: no module named {error.name!r}"
    return f"{type(error).__name__}{_raise_site(error)} (message withheld)"
