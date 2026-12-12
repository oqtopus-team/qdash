"""List and run the agent tools that enabled plugins contribute with ``AgentToolSpec``.

A tool's target is imported and built when it is listed or invoked (see
:mod:`qdash.plugin_sdk.agent_tools` for the contract); a class target receives the plugin's
validated ``plugins.yaml`` config like a hook class. :func:`list_plugin_agent_tools` is
fail-open: a tool whose target cannot be built, or whose metadata (``input_schema``,
``read_only``) cannot be read, is logged and left out. A call to
:func:`invoke_plugin_agent_tool` raises a :class:`AgentToolError` subclass instead, whose
message names the plugin and tool but quotes neither the arguments nor the tool's error.

``arguments`` is checked against the tool's ``input_schema`` before the tool runs. The check
covers the JSON Schema keywords an agent tool schema uses at its top level: ``type: object``,
``required``, ``properties`` with a ``type`` or ``enum``, and ``additionalProperties: false``.
Values compare as JSON does: ``1.0`` is an ``integer`` and equals ``1``, and ``true`` is
neither ``1`` nor a number.
A tool that needs deeper validation checks its arguments itself.

This module is imported by the API, so it depends on nothing but the plugin SDK, the plugin
registry, and the deployment configuration.
"""

from __future__ import annotations

import inspect
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from pydantic import BaseModel

from qdash.common.plugins.errors import PluginError, describe_error
from qdash.common.plugins.registry import get_plugin, iter_agent_tool_specs, plugin_origin
from qdash.common.plugins.targets import build_target

if TYPE_CHECKING:
    from qdash.plugin_sdk import AgentToolContext, AgentToolSpec, PluginSpec

__all__ = [
    "AgentToolArgumentsError",
    "AgentToolError",
    "AgentToolExecutionError",
    "AgentToolNotFoundError",
    "LoadedPluginAgentTool",
    "PluginAgentTool",
    "invoke_plugin_agent_tool",
    "list_plugin_agent_tools",
    "load_plugin_agent_tool",
]

logger = logging.getLogger(__name__)

DEFAULT_INPUT_SCHEMA: Final[Mapping[str, Any]] = {"type": "object"}
_RUN_METHOD: Final = "run"
_JSON_TYPES: Final[Mapping[str, tuple[type, ...]]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (Mapping,),
    "null": (type(None),),
}


class AgentToolError(PluginError):
    """An agent tool cannot be found, rejects its arguments, or fails."""


class AgentToolNotFoundError(AgentToolError, LookupError):
    """No enabled plugin contributes the requested agent tool."""


class AgentToolArgumentsError(AgentToolError, ValueError):
    """The arguments do not satisfy the tool's ``input_schema``."""


class AgentToolExecutionError(AgentToolError, RuntimeError):
    """The tool's target could not be built, raised, or returned a non-JSON result."""


@dataclass(frozen=True)
class PluginAgentTool:
    """An agent tool an enabled plugin contributes, as the agent sees it."""

    plugin_id: str
    name: str
    description: str
    read_only: bool
    input_schema: Mapping[str, Any] = field(default_factory=lambda: dict(DEFAULT_INPUT_SCHEMA))


def _thaw(value: object) -> Any:
    """Return JSON-like ``value`` as plain ``dict`` and ``list`` data, recursively.

    ``AgentToolSpec`` stores its ``input_schema`` read-only; API responses and argument
    checks use plain copies.
    """
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def _tool_label(spec: PluginSpec, tool: AgentToolSpec) -> str:
    return f"agent tool {tool.name!r} of {plugin_origin(spec)}"


def _load(spec: PluginSpec, tool: AgentToolSpec) -> LoadedPluginAgentTool:
    """Import and build the tool's target, check that QDash can call it, and read its metadata.

    Building, inspecting, and describing all run plugin code (a constructor, a ``run`` or
    ``input_schema`` property), so they share one boundary whose error is described without
    the plugin's message.

    Raises:
        AgentToolExecutionError: The target cannot be imported or built, is not callable, or
            its metadata cannot be read.
    """
    label = _tool_label(spec, tool)
    try:
        handler = build_target(spec, tool.target)
        runnable = callable(getattr(handler, _RUN_METHOD, None)) or callable(handler)
        info = _describe(spec, tool, handler) if runnable else None
    except Exception as error:
        msg = f"The {label} cannot be loaded: {describe_error(error)}"
        raise AgentToolExecutionError(msg) from None
    if info is None:
        msg = f"The {label} target {tool.target!r} is neither callable nor has a run method"
        raise AgentToolExecutionError(msg)
    return LoadedPluginAgentTool(info=info, label=label, handler=handler)


def _describe(spec: PluginSpec, tool: AgentToolSpec, handler: object) -> PluginAgentTool:
    schema: Mapping[str, Any] | None = tool.input_schema
    if schema is None:
        declared = getattr(handler, "input_schema", None)
        if isinstance(declared, Mapping) and all(isinstance(key, str) for key in declared):
            schema = declared
    declared_read_only = getattr(handler, "read_only", True)
    read_only = tool.read_only and (
        declared_read_only if isinstance(declared_read_only, bool) else True
    )
    return PluginAgentTool(
        plugin_id=spec.id,
        name=tool.name,
        description=tool.description,
        read_only=read_only,
        input_schema=_thaw(schema if schema is not None else DEFAULT_INPUT_SCHEMA),
    )


def list_plugin_agent_tools() -> tuple[PluginAgentTool, ...]:
    """Return every enabled plugin's agent tools, in plugin id order.

    Fail-open: a tool whose target cannot be built or described is logged and left out.
    """
    tools: list[PluginAgentTool] = []
    for spec, tool in iter_agent_tool_specs():
        try:
            loaded = _load(spec, tool)
        except AgentToolExecutionError as error:
            logger.warning("Skipping %s", error)
            continue
        tools.append(loaded.info)
    return tuple(tools)


def _find_tool(plugin_id: str, tool_name: str) -> tuple[PluginSpec, AgentToolSpec]:
    try:
        spec = get_plugin(plugin_id)
    except Exception as error:
        msg = f"Plugin {plugin_id!r} cannot be loaded: {describe_error(error)}"
        raise AgentToolExecutionError(msg) from None
    if spec is not None:
        for tool in spec.agent_tools:
            if tool.name == tool_name:
                return spec, tool
    msg = f"No enabled plugin {plugin_id!r} contributes an agent tool {tool_name!r}"
    raise AgentToolNotFoundError(msg)


def _matches_type(value: object, expected: object) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    for name in names:
        types = _JSON_TYPES.get(name) if isinstance(name, str) else None
        if types is None:
            # An unknown type keyword is not checked.
            return True
        if isinstance(value, bool) and name in ("integer", "number"):
            continue
        if isinstance(value, types):
            return True
        # JSON has one number type, so ``1.0`` is an integer.
        if name == "integer" and isinstance(value, float) and _is_integral(value):
            return True
    return False


def _is_integral(value: float) -> bool:
    return math.isfinite(value) and float(value).is_integer()


def _json_equal(left: object, right: object) -> bool:
    """Compare as JSON values: ``true`` is not ``1``, ``1`` equals ``1.0``, recursively."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(map(_json_equal, left, right))
    if isinstance(left, (Mapping, list, tuple)) or isinstance(right, (Mapping, list, tuple)):
        return False
    return left == right


def _check_arguments(label: str, schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    """Check ``arguments`` against the top-level keywords of ``schema``.

    Raises:
        AgentToolArgumentsError: The schema does not take an object, or an argument is
            missing, unexpected, or of the wrong type.
    """
    problems: list[str] = []
    if "type" in schema and not _matches_type(arguments, schema["type"]):
        problems.append(f"the input schema takes type {schema['type']}, not an object")
    required = schema.get("required", [])
    if isinstance(required, list):
        problems.extend(
            f"missing required argument {name!r}"
            for name in required
            if isinstance(name, str) and name not in arguments
        )
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping):
        properties = {}
    for name, value in arguments.items():
        declaration = properties.get(name)
        if declaration is None:
            if schema.get("additionalProperties") is False:
                problems.append(f"unexpected argument {name!r}")
            continue
        if not isinstance(declaration, Mapping):
            continue
        if "type" in declaration and not _matches_type(value, declaration["type"]):
            problems.append(f"argument {name!r} must be of type {declaration['type']}")
        enum = declaration.get("enum")
        if isinstance(enum, list) and not any(_json_equal(value, item) for item in enum):
            problems.append(f"argument {name!r} must be one of the allowed values")
    if problems:
        msg = f"The {label} rejects its arguments: " + "; ".join(problems)
        raise AgentToolArgumentsError(msg)


def _takes_context(handler: object) -> bool:
    """Return whether a function tool takes ``(arguments, context)`` rather than ``(arguments)``."""
    try:
        parameters = list(inspect.signature(handler).parameters.values())  # ty: ignore[invalid-argument-type]
    except (TypeError, ValueError):
        return True
    positional = [
        p
        for p in parameters
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    variadic = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters)
    return variadic or len(positional) >= 2


def _call(handler: object, arguments: Mapping[str, Any], context: AgentToolContext) -> object:
    method = getattr(handler, _RUN_METHOD, None)
    if callable(method):
        return method(arguments, context)
    if not callable(handler):
        msg = "Agent tool target is neither callable nor has a run method"
        raise AgentToolExecutionError(msg)
    if _takes_context(handler):
        return handler(arguments, context)
    return handler(arguments)


def _to_json(label: str, result: object) -> object:
    """Return ``result`` as plain, strict JSON data.

    A Pydantic model is dumped in JSON mode first. ``NaN`` and the infinities are rejected
    anywhere in the result, since a JSON response cannot carry them.

    Raises:
        AgentToolExecutionError: The result, or its model's serializer, is not strict JSON.
            The serializer's own error is described by type only.
    """
    try:
        data = result.model_dump(mode="json") if isinstance(result, BaseModel) else result
        return json.loads(json.dumps(data, allow_nan=False))
    except Exception as error:
        msg = (
            f"The {label} returned {type(result).__name__}, which is not strict JSON: "
            f"{describe_error(error)}"
        )
        raise AgentToolExecutionError(msg) from None


@dataclass(frozen=True)
class LoadedPluginAgentTool:
    """One built instance of a plugin agent tool and the metadata read from that instance.

    A caller checks ``info`` (such as ``read_only``) and then calls :meth:`invoke` on the same
    object, so the instance that was authorized is the instance that runs: a target is never
    built twice for one invocation.
    """

    info: PluginAgentTool
    label: str
    handler: object = field(repr=False)

    def invoke(self, arguments: Mapping[str, Any], context: AgentToolContext) -> object:
        """Run this instance with ``arguments`` and return its strict JSON result.

        Raises:
            AgentToolArgumentsError: ``arguments`` does not satisfy ``info.input_schema``.
            AgentToolExecutionError: The tool raised or returned a result that is not strict
                JSON. The tool's own error is described by type only.
        """
        _check_arguments(self.label, self.info.input_schema, arguments)
        try:
            result = _call(self.handler, dict(arguments), context)
        except AgentToolError:
            raise
        except Exception as error:
            msg = f"The {self.label} failed: {describe_error(error)}"
            raise AgentToolExecutionError(msg) from None
        return _to_json(self.label, result)


def load_plugin_agent_tool(plugin_id: str, tool_name: str) -> LoadedPluginAgentTool:
    """Build tool ``tool_name`` of plugin ``plugin_id`` once and read its metadata.

    Raises:
        AgentToolNotFoundError: No enabled plugin ``plugin_id`` contributes ``tool_name``.
        AgentToolExecutionError: The tool's target cannot be loaded or described. The
            target's own error is described by type only.
    """
    spec, tool = _find_tool(plugin_id, tool_name)
    return _load(spec, tool)


def invoke_plugin_agent_tool(
    plugin_id: str,
    tool_name: str,
    arguments: Mapping[str, Any],
    context: AgentToolContext,
) -> object:
    """Load the tool and run it once, without a permission check; see :class:`LoadedPluginAgentTool`.

    Raises:
        AgentToolNotFoundError: No enabled plugin ``plugin_id`` contributes ``tool_name``.
        AgentToolArgumentsError: ``arguments`` does not satisfy the tool's ``input_schema``.
        AgentToolExecutionError: The tool cannot be loaded, raised, or returned a result that
            is not strict JSON. The tool's own error is described by type only.
    """
    return load_plugin_agent_tool(plugin_id, tool_name).invoke(arguments, context)
