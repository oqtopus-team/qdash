"""Before-hook decisions, closable hooks, and the extension specs a ``PluginSpec`` lists."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolSpec,
    ApiRouteSpec,
    BeforeEvent,
    BeforeExecutionEvent,
    BeforeHookListener,
    BeforeHookSpec,
    BeforeTaskEvent,
    ClosableHook,
    ExporterSpec,
    InterceptDecision,
    PluginSpec,
)


def _spec(**specs: object) -> PluginSpec:
    return PluginSpec(
        id="my-lab",
        name="My Lab",
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        **specs,  # ty: ignore[invalid-argument-type]
    )


def test_intercept_decision_allows_by_default() -> None:
    decision = InterceptDecision()

    assert decision.allow
    assert decision.reason == ""
    assert decision.overrides == {}
    assert InterceptDecision().overrides is not decision.overrides


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"allow": "no"}, "allow must be a bool"),
        ({"allow": 0}, "allow must be a bool"),
        ({"reason": 42}, "reason must be a str"),
        ({"overrides": ["shots"]}, "overrides must be a mapping"),
        ({"overrides": {1: "one"}}, "overrides must have str keys"),
    ],
)
def test_intercept_decision_rejects_malformed_fields(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(TypeError, match=message):
        InterceptDecision(**fields)


def test_intercept_decision_copies_its_overrides_into_a_read_only_mapping() -> None:
    source = {"shots": 1024}

    decision = InterceptDecision(overrides=MappingProxyType(source))
    source["shots"] = 1

    assert decision.overrides == {"shots": 1024}
    assert type(decision.overrides) is MappingProxyType


def test_before_events_are_before_events() -> None:
    assert isinstance(BeforeExecutionEvent(qids=("0",)), BeforeEvent)
    assert isinstance(BeforeTaskEvent(task_name="CheckT1", qid="0"), BeforeEvent)


def test_an_object_with_on_before_is_a_before_listener() -> None:
    class Gate:
        def on_before(self, event: BeforeEvent) -> InterceptDecision | None:
            return InterceptDecision(allow=False, reason=event.event_type)

    assert isinstance(Gate(), BeforeHookListener)
    assert not isinstance(object(), BeforeHookListener)


def test_an_object_with_close_is_closable() -> None:
    class Hook:
        def close(self, timeout: float | None = None) -> object:
            return timeout

    assert isinstance(Hook(), ClosableHook)
    assert not isinstance(object(), ClosableHook)


def test_a_spec_keeps_its_extension_specs() -> None:
    before = BeforeHookSpec(name="gate-runs", target="lab.gate:Gate", events=("task.before_run",))
    route = ApiRouteSpec(name="reports", target="lab.api:router", prefix="/reports")
    tool = AgentToolSpec(name="lookup-fridge", target="lab.tools:lookup", description="Fridge.")
    exporter = ExporterSpec(name="otel", target="lab.otel:Exporter", events=("task.failed",))

    spec = _spec(
        before_hooks=(before,),
        routes=(route,),
        agent_tools=(tool,),
        exporters=(exporter,),
        config_schema="lab.config:LabConfig",
    )

    assert spec.before_hooks == (before,)
    assert spec.routes == (route,)
    assert spec.agent_tools == (tool,)
    assert spec.exporters == (exporter,)
    assert spec.config_schema == "lab.config:LabConfig"


@pytest.mark.parametrize(
    ("field", "item"),
    [
        ("before_hooks", BeforeHookSpec(name="gate", target="lab.gate:Gate")),
        ("routes", ApiRouteSpec(name="reports", target="lab.api:router")),
        ("agent_tools", AgentToolSpec(name="lookup", target="lab.tools:lookup")),
        ("exporters", ExporterSpec(name="otel", target="lab.otel:Exporter")),
    ],
)
def test_a_spec_rejects_duplicate_extension_names(field: str, item: object) -> None:
    with pytest.raises(ValueError, match="more than once"):
        _spec(**{field: (item, item)})


@pytest.mark.parametrize("field", ["before_hooks", "routes", "agent_tools", "exporters"])
def test_a_spec_rejects_an_extension_list(field: str) -> None:
    with pytest.raises(TypeError, match="must be a tuple of"):
        _spec(**{field: []})


@pytest.mark.parametrize("reference", ["lab.config", "lab config:Model", ":Model"])
def test_a_spec_rejects_a_malformed_config_schema(reference: str) -> None:
    with pytest.raises(ValueError, match="config schema reference"):
        _spec(config_schema=reference)


@pytest.mark.parametrize("prefix", ["reports", "/reports/", "/a b", "//"])
def test_a_route_rejects_a_malformed_prefix(prefix: str) -> None:
    with pytest.raises(ValueError, match="prefix"):
        ApiRouteSpec(name="reports", target="lab.api:router", prefix=prefix)


def test_a_route_accepts_a_nested_prefix() -> None:
    assert ApiRouteSpec(name="r", target="lab.api:router", prefix="/v1/reports").prefix


@pytest.mark.parametrize("spec_type", [BeforeHookSpec, ExporterSpec])
def test_event_filters_must_be_tuples_of_names(spec_type: type) -> None:
    with pytest.raises(TypeError, match="events must be a tuple"):
        spec_type(name="gate", target="lab.gate:Gate", events=["task.before_run"])
    with pytest.raises(ValueError, match="must be a non-empty string"):
        spec_type(name="gate", target="lab.gate:Gate", events=(" ",))


def test_an_agent_tool_rejects_a_non_string_description() -> None:
    with pytest.raises(TypeError, match="description must be a string"):
        AgentToolSpec(name="lookup", target="lab.tools:lookup", description=None)  # ty: ignore[invalid-argument-type]


def test_an_agent_tool_keeps_its_flag_and_a_frozen_copy_of_its_schema() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"fridge": {"type": "string", "enum": ["A", "B"]}},
        "required": ["fridge"],
    }
    tool = AgentToolSpec(
        name="lookup", target="lab.tools:lookup", read_only=False, input_schema=schema
    )
    schema["required"].append("extra")
    schema["properties"]["fridge"]["type"] = "integer"
    schema["properties"]["fridge"]["enum"].append("C")

    assert tool.read_only is False
    assert tool.input_schema is not None
    assert tool.input_schema["required"] == ("fridge",)
    assert tool.input_schema["properties"]["fridge"] == {"type": "string", "enum": ("A", "B")}
    assert hash(tool) == hash(
        AgentToolSpec(name="lookup", target="lab.tools:lookup", read_only=False)
    )
    assert AgentToolSpec(name="lookup", target="lab.tools:lookup").read_only is True


def test_a_registered_agent_tool_schema_cannot_be_mutated() -> None:
    tool = AgentToolSpec(
        name="lookup",
        target="lab.tools:lookup",
        input_schema={"type": "object", "properties": {"fridge": {"type": "string"}}},
    )
    schema: Any = tool.input_schema

    with pytest.raises(TypeError):
        schema["type"] = "array"
    with pytest.raises(TypeError):
        schema["properties"]["fridge"]["type"] = "integer"


@pytest.mark.parametrize(
    "keywords",
    [{"read_only": "yes"}, {"input_schema": ["type"]}, {"input_schema": {1: "object"}}],
)
def test_an_agent_tool_rejects_a_malformed_flag_or_schema(keywords: dict[str, object]) -> None:
    with pytest.raises(TypeError):
        AgentToolSpec(name="lookup", target="lab.tools:lookup", **keywords)  # ty: ignore[invalid-argument-type]


def test_a_before_hook_is_fail_open_unless_it_opts_in() -> None:
    assert BeforeHookSpec(name="gate", target="lab.gate:Gate").fail_closed is False
    assert BeforeHookSpec(name="gate", target="lab.gate:Gate", fail_closed=True).fail_closed


def test_before_hook_fail_closed_must_be_a_bool() -> None:
    with pytest.raises(TypeError, match="fail_closed"):
        BeforeHookSpec(name="gate", target="lab.gate:Gate", fail_closed="yes")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("prefix", ["", "/reports"])
def test_route_groups_may_share_a_prefix_under_distinct_names(prefix: str) -> None:
    spec = _spec(
        routes=(
            ApiRouteSpec(name="read", target="lab.api:read", prefix=prefix),
            ApiRouteSpec(name="write", target="lab.api:write", prefix=prefix),
        )
    )

    assert [route.name for route in spec.routes] == ["read", "write"]


def test_a_spec_rejects_route_groups_sharing_a_name() -> None:
    with pytest.raises(ValueError, match=r"route .* more than once"):
        _spec(
            routes=(
                ApiRouteSpec(name="api", target="lab.api:one"),
                ApiRouteSpec(name="api", target="lab.api:two", prefix="/v2"),
            )
        )


def test_route_groups_with_distinct_prefixes_are_accepted() -> None:
    spec = _spec(
        routes=(
            ApiRouteSpec(name="root", target="lab.api:root"),
            ApiRouteSpec(name="reports", target="lab.api:reports", prefix="/reports"),
        )
    )

    assert [route.prefix for route in spec.routes] == ["", "/reports"]
