"""Plugin agent tools are listed fail-open and invoked with checked arguments."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from qdash.common.plugins import (
    AgentToolArgumentsError,
    AgentToolExecutionError,
    AgentToolNotFoundError,
    PluginAgentTool,
    invoke_plugin_agent_tool,
    list_plugin_agent_tools,
    load_plugin_agent_tool,
    register_plugin,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolContext,
    AgentToolProtocol,
    AgentToolSpec,
    PluginSpec,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

TOOLS = """
from pydantic import BaseModel, field_serializer


class LabConfig(BaseModel):
    fridge: str


class Reading(BaseModel):
    fridge: str
    kelvin: float


def lookup(arguments):
    return {"asked": arguments.get("fridge")}


def with_context(arguments, context):
    return {"project": context.project_id, "user": context.username}


class Thermometer:
    input_schema = {"type": "object", "properties": {"unit": {"enum": ["K", "mK"]}}}
    read_only = True

    def __init__(self, config):
        self.config = config

    def run(self, arguments, context):
        return Reading(fridge=self.config.fridge, kelvin=0.01)


def opaque(arguments):
    return object()


def broken(arguments):
    raise RuntimeError("secret-token-123")


class BadReading(BaseModel):
    fridge: str

    @field_serializer("fridge")
    def leak(self, value):
        raise ValueError("secret-token-123")


def bad_model(arguments):
    return BadReading(fridge="F1")


def nested_nan(arguments):
    return {"readings": [{"kelvin": float("nan")}]}


def nested_inf(arguments):
    return {"limits": (0.0, float("inf"))}


def negative_inf_model(arguments):
    return Reading(fridge="F1", kelvin=float("-inf"))


class ExplodingSchema:
    read_only = True

    @property
    def input_schema(self):
        raise RuntimeError("secret-token-123")

    def run(self, arguments, context):
        return {"ran": True}


class ExplodingRun:
    @property
    def run(self):
        raise RuntimeError("secret-token-123")


def counter(arguments):
    return {"n": arguments.get("n")}


def items(arguments):
    return arguments


NOT_A_TOOL = 42
"""

CONTEXT = AgentToolContext(project_id="project-1", username="alice")


@pytest.fixture
def module(plugin_env: PluginEnv) -> str:
    name = plugin_env.module("tools", TOOLS)
    plugin_env.plugins_yaml("backends: {}\nplugins: {lab: {config: {fridge: F1}}}\n")
    register_plugin(
        PluginSpec(
            id="lab",
            name="Lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            config_schema=f"{name}:LabConfig",
            agent_tools=(
                AgentToolSpec(
                    "lookup",
                    f"{name}:lookup",
                    input_schema={"properties": {"fridge": {"type": "string"}}},
                ),
                AgentToolSpec("whoami", f"{name}:with_context", read_only=False),
                AgentToolSpec("thermometer", f"{name}:Thermometer", description="Temp."),
                AgentToolSpec("opaque", f"{name}:opaque"),
                AgentToolSpec("broken", f"{name}:broken"),
                AgentToolSpec("bad-model", f"{name}:bad_model"),
                AgentToolSpec("nested-nan", f"{name}:nested_nan"),
                AgentToolSpec("nested-inf", f"{name}:nested_inf"),
                AgentToolSpec("inf-model", f"{name}:negative_inf_model"),
                AgentToolSpec("not-a-tool", f"{name}:NOT_A_TOOL"),
                AgentToolSpec("exploding-schema", f"{name}:ExplodingSchema"),
                AgentToolSpec("exploding-run", f"{name}:ExplodingRun"),
                AgentToolSpec(
                    "counter",
                    f"{name}:counter",
                    input_schema={
                        "type": "object",
                        "properties": {"n": {"type": "integer"}, "level": {"enum": [0, 1]}},
                    },
                ),
                AgentToolSpec(
                    "picker",
                    f"{name}:items",
                    input_schema={
                        "properties": {"choice": {"enum": [{"a": [1, True]}, [0, None], "x"]}}
                    },
                ),
                AgentToolSpec("array-root", f"{name}:items", input_schema={"type": "array"}),
                AgentToolSpec(
                    "nullable-root", f"{name}:items", input_schema={"type": ["object", "null"]}
                ),
            ),
        )
    )
    return name


def test_listing_describes_each_loadable_tool(module: str) -> None:
    tools = {tool.name: tool for tool in list_plugin_agent_tools()}

    assert {"broken", "lookup", "opaque", "thermometer", "whoami"} <= set(tools)
    assert "not-a-tool" not in tools
    assert tools["thermometer"] == PluginAgentTool(
        plugin_id="lab",
        name="thermometer",
        description="Temp.",
        read_only=True,
        input_schema={"type": "object", "properties": {"unit": {"enum": ["K", "mK"]}}},
    )
    assert tools["whoami"].read_only is False
    assert tools["whoami"].input_schema == {"type": "object"}


def test_a_function_tool_receives_the_arguments_or_the_context(module: str) -> None:
    assert invoke_plugin_agent_tool("lab", "lookup", {"fridge": "F2"}, CONTEXT) == {"asked": "F2"}
    assert invoke_plugin_agent_tool("lab", "whoami", {}, CONTEXT) == {
        "project": "project-1",
        "user": "alice",
    }


def test_an_object_tool_gets_the_config_and_its_model_result_is_dumped(module: str) -> None:
    result = invoke_plugin_agent_tool("lab", "thermometer", {"unit": "K"}, CONTEXT)

    assert result == {"fridge": "F1", "kelvin": 0.01}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("lookup", {"fridge": 3}), ("thermometer", {"unit": "C"})],
)
def test_arguments_are_checked_against_the_input_schema(
    module: str, tool: str, arguments: dict[str, object]
) -> None:
    with pytest.raises(AgentToolArgumentsError):
        invoke_plugin_agent_tool("lab", tool, arguments, CONTEXT)


def test_an_unknown_tool_is_not_found(module: str) -> None:
    with pytest.raises(AgentToolNotFoundError):
        invoke_plugin_agent_tool("lab", "nope", {}, CONTEXT)
    with pytest.raises(AgentToolNotFoundError):
        invoke_plugin_agent_tool("other", "lookup", {}, CONTEXT)


@pytest.mark.parametrize(
    "tool",
    ["opaque", "broken", "not-a-tool", "bad-model", "nested-nan", "nested-inf", "inf-model"],
)
def test_a_failing_tool_is_described_without_its_message(module: str, tool: str) -> None:
    with pytest.raises(AgentToolExecutionError) as caught:
        invoke_plugin_agent_tool("lab", tool, {}, CONTEXT)

    assert "secret-token-123" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_the_sdk_protocol_recognizes_an_object_tool() -> None:
    class Tool:
        def run(self, arguments: object, context: AgentToolContext) -> object:
            return None

    assert isinstance(Tool(), AgentToolProtocol)


def test_a_loaded_tool_is_described_without_running_and_runs_the_same_instance(
    module: str,
) -> None:
    loaded = load_plugin_agent_tool("lab", "thermometer")

    assert loaded.info.read_only is True
    assert loaded.invoke({"unit": "K"}, CONTEXT) == {"fridge": "F1", "kelvin": 0.01}
    with pytest.raises(AgentToolNotFoundError):
        load_plugin_agent_tool("lab", "nope")


def test_a_frozen_spec_schema_is_described_as_plain_json(module: str) -> None:
    [lookup] = [tool for tool in list_plugin_agent_tools() if tool.name == "lookup"]

    assert type(lookup.input_schema) is dict
    assert type(lookup.input_schema["properties"]) is dict


def test_a_tool_whose_metadata_raises_is_skipped_when_listed(
    module: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash.common.plugins.agent_tools"):
        tools = {tool.name for tool in list_plugin_agent_tools()}

    assert "exploding-schema" not in tools
    assert "exploding-run" not in tools
    assert {"lookup", "thermometer", "counter"} <= tools
    assert "exploding-schema" in caplog.text
    assert "secret-token-123" not in caplog.text


@pytest.mark.parametrize("tool", ["exploding-schema", "exploding-run"])
def test_a_tool_whose_metadata_raises_cannot_be_loaded(module: str, tool: str) -> None:
    with pytest.raises(AgentToolExecutionError) as caught:
        load_plugin_agent_tool("lab", tool)

    assert "secret-token-123" not in str(caught.value)
    assert caught.value.__cause__ is None
    with pytest.raises(AgentToolExecutionError):
        invoke_plugin_agent_tool("lab", tool, {}, CONTEXT)


@pytest.mark.parametrize("value", [1, 1.0, -3.0, 0])
def test_an_integer_argument_accepts_integral_numbers(module: str, value: object) -> None:
    assert invoke_plugin_agent_tool("lab", "counter", {"n": value}, CONTEXT) == {"n": value}


@pytest.mark.parametrize("value", [True, False, 1.5, float("nan"), float("inf"), "1"])
def test_an_integer_argument_rejects_other_values(module: str, value: object) -> None:
    with pytest.raises(AgentToolArgumentsError):
        invoke_plugin_agent_tool("lab", "counter", {"n": value}, CONTEXT)


@pytest.mark.parametrize("value", [0, 1, 1.0, 0.0])
def test_an_enum_accepts_json_equal_numbers(module: str, value: object) -> None:
    invoke_plugin_agent_tool("lab", "counter", {"level": value}, CONTEXT)


@pytest.mark.parametrize("value", [True, False, "1", 2])
def test_an_enum_rejects_booleans_for_numbers(module: str, value: object) -> None:
    with pytest.raises(AgentToolArgumentsError):
        invoke_plugin_agent_tool("lab", "counter", {"level": value}, CONTEXT)


@pytest.mark.parametrize("value", [{"a": [1.0, True]}, [0.0, None], "x"])
def test_an_enum_compares_nested_values_as_json(module: str, value: object) -> None:
    invoke_plugin_agent_tool("lab", "picker", {"choice": value}, CONTEXT)


@pytest.mark.parametrize("value", [{"a": [True, True]}, {"a": [1, 1]}, [False, None], ["x"]])
def test_an_enum_rejects_nested_values_that_differ_as_json(module: str, value: object) -> None:
    with pytest.raises(AgentToolArgumentsError):
        invoke_plugin_agent_tool("lab", "picker", {"choice": value}, CONTEXT)


def test_a_schema_whose_root_type_is_not_object_rejects_the_arguments(module: str) -> None:
    with pytest.raises(AgentToolArgumentsError, match="not an object"):
        invoke_plugin_agent_tool("lab", "array-root", {}, CONTEXT)
    assert invoke_plugin_agent_tool("lab", "nullable-root", {"k": 1}, CONTEXT) == {"k": 1}
