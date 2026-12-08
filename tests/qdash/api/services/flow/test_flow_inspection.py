"""Tests for reading a flow's Prefect name and parameter schema from source."""

import json
from typing import Any

import pytest

from qdash.api.services.flow.flow_inspection import FlowInspectionError, inspect_flow_source


def _properties(source: str, function_name: str = "f") -> dict[str, Any]:
    return inspect_flow_source(source, function_name).parameter_schema["properties"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("@flow\ndef my_cool_flow(): pass\n", "my-cool-flow"),
        ("@flow()\nasync def my_cool_flow(): pass\n", "my-cool-flow"),
        ('@flow(name="Custom Name")\ndef my_cool_flow(): pass\n', "Custom Name"),
        ('@prefect.flow(name="Dotted")\ndef my_cool_flow(): pass\n', "Dotted"),
        ('@calibration_flow(name="Calib", session_name="S")\ndef x_y(): pass\n', "Calib"),
        ('@calibration_flow(session_name="S")\ndef x_y(): pass\n', "x-y"),
        ("@flow(name=NAME)\ndef x_y(): pass\n", "x-y"),
        ('@task(name="not-a-flow")\ndef x_y(): pass\n', "x-y"),
    ],
)
def test_flow_name_follows_prefect(source: str, expected: str) -> None:
    """The decorator's literal name wins; otherwise underscores become hyphens."""
    function_name = "my_cool_flow" if "my_cool_flow" in source else "x_y"
    assert inspect_flow_source(source, function_name).flow_name == expected


def test_parameter_schema_matches_prefect_for_simple_annotations() -> None:
    """Simple annotations map to the JSON types Prefect records (checked against 3.9.6)."""
    source = """
from typing import Any, Optional, Union

def f(
    a: int,
    b: str = "x",
    c: list[str] | None = None,
    d: bool = False,
    e=3,
    g: dict | None = None,
    h: float = 1.0,
    i: Optional[int] = None,
    j: dict[str, int] = {},
    k: "list[float]" = [1.0],
    *,
    m: Union[int, str] = 1,
    n: Any = None,
):
    pass
"""
    schema = inspect_flow_source(source, "f").parameter_schema

    assert schema == {
        "title": "Parameters",
        "type": "object",
        "properties": {
            "a": {"position": 0, "title": "a", "type": "integer"},
            "b": {"default": "x", "position": 1, "title": "b", "type": "string"},
            "c": {
                "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
                "default": None,
                "position": 2,
                "title": "c",
            },
            "d": {"default": False, "position": 3, "title": "d", "type": "boolean"},
            "e": {"default": 3, "position": 4, "title": "e"},
            "g": {
                "anyOf": [{"additionalProperties": True, "type": "object"}, {"type": "null"}],
                "default": None,
                "position": 5,
                "title": "g",
            },
            "h": {"default": 1.0, "position": 6, "title": "h", "type": "number"},
            "i": {
                "anyOf": [{"type": "integer"}, {"type": "null"}],
                "default": None,
                "position": 7,
                "title": "i",
            },
            "j": {
                "additionalProperties": {"type": "integer"},
                "default": {},
                "position": 8,
                "title": "j",
                "type": "object",
            },
            "k": {
                "default": [1.0],
                "items": {"type": "number"},
                "position": 9,
                "title": "k",
                "type": "array",
            },
            "m": {
                "anyOf": [{"type": "integer"}, {"type": "string"}],
                "default": 1,
                "position": 10,
                "title": "m",
            },
            "n": {"default": None, "position": 11, "title": "n"},
        },
        "required": ["a"],
        "definitions": {},
    }


def test_parameter_schema_omits_required_when_every_parameter_has_a_default() -> None:
    """Prefect leaves ``required`` out when nothing is required."""
    schema = inspect_flow_source("def f(a=1):\n    pass\n", "f").parameter_schema

    assert schema == {
        "title": "Parameters",
        "type": "object",
        "properties": {"a": {"default": 1, "position": 0, "title": "a"}},
        "definitions": {},
    }


def test_parameter_schema_records_no_default_for_an_expression() -> None:
    """A default that is not a literal is optional but has no recorded value."""
    properties = _properties("import os\ndef f(path: str = os.getcwd()):\n    pass\n")

    assert properties["path"] == {"position": 0, "title": "path", "type": "string"}


def test_parameter_schema_leaves_unknown_annotations_untyped() -> None:
    """A model or other non-builtin annotation is recorded without a type."""
    properties = _properties("def f(spec: MySpec, maybe: MySpec | None = None):\n    pass\n")

    assert properties["spec"] == {"position": 0, "title": "spec"}
    assert properties["maybe"] == {"default": None, "position": 1, "title": "maybe"}


def test_parameter_schema_ignores_var_args() -> None:
    """``*args`` and ``**kwargs`` are not parameters Prefect can fill."""
    properties = _properties("def f(a: int, *args, b: int = 1, **kwargs):\n    pass\n")

    assert list(properties) == ["a", "b"]


def test_only_a_top_level_function_is_inspected() -> None:
    """A nested function of the same name is not the flow."""
    source = "class C:\n    def f(self):\n        pass\n"

    with pytest.raises(FlowInspectionError, match="'f' not found"):
        inspect_flow_source(source, "f")


def test_a_syntax_error_is_reported() -> None:
    """Unparsable source raises a FlowInspectionError."""
    with pytest.raises(FlowInspectionError, match="syntax error"):
        inspect_flow_source("def f(:\n", "f")


@pytest.mark.parametrize(
    ("default", "expected"),
    [
        ("(1, 2)", [1, 2]),
        ("{'b', 'a'}", ["a", "b"]),
        ("{1, 'a'}", ["a", 1]),
        ("{'k': (1, {2})}", {"k": [1, [2]]}),
        ("[None, True, 1.5]", [None, True, 1.5]),
    ],
)
def test_literal_defaults_are_recorded_as_json(default: str, expected: object) -> None:
    """Tuples and sets become lists, sets sorted, so the schema always serializes."""
    schema = inspect_flow_source(f"def f(x={default}):\n    pass\n", "f").parameter_schema

    assert schema["properties"]["x"]["default"] == expected
    json.dumps(schema, allow_nan=False)


@pytest.mark.parametrize(
    "default",
    ["b'raw'", "1j", "1e999", "{1: 'a'}", "[b'raw']", "{'k': 2j}"],
)
def test_defaults_json_cannot_carry_are_omitted(default: str) -> None:
    """Bytes, complex, non-finite floats and non-string keys leave the default unrecorded."""
    schema = inspect_flow_source(f"def f(x={default}):\n    pass\n", "f").parameter_schema

    assert schema["properties"]["x"] == {"position": 0, "title": "x"}
    assert "required" not in schema
    json.dumps(schema, allow_nan=False)
