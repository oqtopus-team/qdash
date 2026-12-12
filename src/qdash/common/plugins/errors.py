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

import keyword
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
    "missing_module_name",
]


class PluginError(Exception):
    """An error QDash raises about a plugin; its message names things but quotes no values."""


class PluginConfigError(PluginError, ValueError):
    """A plugin's ``plugins.yaml`` config does not validate into its ``config_schema``."""


class PluginImportError(PluginError, ImportError):
    """A plugin's spec or target cannot be imported or built.

    ``missing_module`` is the dotted name of the module whose absence caused the failure,
    when that is known; it is an identifier, never a message the cause carried.
    """

    def __init__(self, *args: object, missing_module: str | None = None) -> None:
        super().__init__(*args)
        self.missing_module = missing_module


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


def missing_module_name(error: BaseException) -> str | None:
    """Return the module a ``ModuleNotFoundError`` names, when it is a dotted identifier.

    Anything else a library put in ``name``, such as a URL, could carry a value, so it is
    never returned.
    """
    if not isinstance(error, ModuleNotFoundError) or not isinstance(error.name, str):
        return None
    parts = error.name.split(".")
    if not all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
        return None
    return error.name


def describe_error(error: BaseException) -> str:
    """Describe ``error`` for logs and reports without quoting values it may carry.

    QDash's plugin errors keep their message. A missing module is named when its name is a
    dotted identifier (see :func:`missing_module_name`). Any other exception
    is described by its type and the innermost frame that raised it; its message, which may
    quote a secret from the plugin's config, is withheld.
    """
    if isinstance(error, _SAFE_ERRORS):
        return f"{type(error).__name__}: {error}"
    missing = missing_module_name(error)
    if missing is not None:
        return f"ModuleNotFoundError: no module named {missing!r}"
    return f"{type(error).__name__}{_raise_site(error)} (message withheld)"
