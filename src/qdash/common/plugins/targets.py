"""Import and build the hook, before-hook, and exporter targets a plugin names.

A target is a ``"<module>:<attribute.path>"`` reference. A target that is a class is built
once; when its constructor takes a ``config`` parameter by keyword, it receives the plugin's
``plugins.yaml`` ``config`` mapping, validated into the plugin's ``config_schema`` when the
plugin declares one. A config the schema rejects raises :class:`PluginConfigError`, whose
message and exception chain quote none of the config's values.

This module is imported by the API and the worker, so it depends on nothing but the plugin
SDK, Pydantic, and the deployment configuration.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
from typing import TYPE_CHECKING, Any, Final

from pydantic import BaseModel, ValidationError

from qdash.common.config.plugins import describe_validation_error, get_plugin_config
from qdash.common.plugins.errors import PluginConfigError, describe_error

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.plugin_sdk import PluginSpec

__all__ = [
    "build_target",
    "call_with_config",
    "import_target",
    "load_plugin_config",
    "validate_plugin_config",
]

_CONFIG_PARAMETER: Final = "config"
_KEYWORD_PARAMETER_KINDS: Final = (
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.KEYWORD_ONLY,
)


def import_target(reference: str) -> object:
    """Import ``"<module>:<attribute.path>"`` and return the attribute."""
    module, _, attribute = reference.partition(":")
    target: object = importlib.import_module(module)
    for part in attribute.split("."):
        target = getattr(target, part)
    return target


def load_plugin_config(spec: PluginSpec) -> object:
    """Return the plugin's ``plugins.yaml`` ``config``, validated into its ``config_schema``.

    See :func:`validate_plugin_config`, which this calls with the deployment's ``config``.

    Raises:
        PluginConfigError: ``config_schema`` names something that is not callable, or the
            schema rejected the mapping.
        Exception: Importing ``config_schema`` failed.
    """
    return validate_plugin_config(spec, get_plugin_config(spec.id))


def validate_plugin_config(spec: PluginSpec, raw: dict[str, Any]) -> object:
    """Return ``raw``, a plugin's ``config`` mapping, validated into its ``config_schema``.

    Without a schema the mapping is returned as it is. A Pydantic model validates the
    mapping, a dataclass is built from it by keyword, and any other callable is called with it.

    Raises:
        PluginConfigError: ``config_schema`` names something that is not callable, or the
            schema rejected the mapping. The exception chain is dropped, since the schema's
            own error may quote the values.
        Exception: Importing ``config_schema`` failed.
    """
    if spec.config_schema is None:
        return raw
    schema = import_target(spec.config_schema)
    if not callable(schema):
        msg = (
            f"Plugin {spec.id!r} config schema {spec.config_schema!r} is "
            f"{type(schema).__name__}, not a model, dataclass, or callable"
        )
        raise PluginConfigError(msg)
    try:
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            return schema.model_validate(raw)
        if isinstance(schema, type) and dataclasses.is_dataclass(schema):
            return schema(**raw)
        return schema(raw)
    except ValidationError as error:
        problem = describe_validation_error(error)
    except Exception as error:
        problem = describe_error(error)
    # Raised outside the handler so the schema's error is not even the implicit context.
    msg = f"Plugin {spec.id!r} config is rejected by {spec.config_schema!r}: {problem}"
    raise PluginConfigError(msg)


def _accepts_config(target: Callable[..., object]) -> bool:
    """Return whether ``target`` declares a ``config`` parameter it can take by keyword."""
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(_CONFIG_PARAMETER)
    return parameter is not None and parameter.kind in _KEYWORD_PARAMETER_KINDS


def call_with_config(spec: PluginSpec, factory: Callable[..., object]) -> object:
    """Call ``factory``, passing the plugin's config when it takes a ``config`` parameter.

    Raises:
        Exception: The config validation or ``factory`` failed.
    """
    if _accepts_config(factory):
        return factory(config=load_plugin_config(spec))
    return factory()


def build_target(spec: PluginSpec, reference: str) -> object:
    """Import ``reference`` and, when it is a class, build it with the plugin's config.

    Raises:
        Exception: The import, the config validation, or the constructor failed.
    """
    target = import_target(reference)
    if not isinstance(target, type):
        return target
    return call_with_config(spec, target)
