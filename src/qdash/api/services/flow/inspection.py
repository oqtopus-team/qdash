"""Read a flow's Prefect name and parameter schema from its source without importing it.

The API registers saved flows with Prefect directly, but it neither installs Prefect's
flow runtime nor the calibration stack those flows import, so it cannot load the module.
Instead this parses the source with :mod:`ast` and derives what Prefect would record: the
flow name (``@flow(name=...)`` or the function name with ``_`` replaced by ``-``) and an
OpenAPI parameter schema shaped like the one Prefect builds from the signature. Only simple
annotations are mapped to JSON types; anything else is recorded without a type, which is
enough because the schema is recorded on the deployment, not enforced.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from typing import Any

from qdash.api.services.flow.flow_metadata import is_flow_decorator

_SCALAR_TYPES: dict[str, str] = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
}
_LIST_NAMES = frozenset({"list", "List", "Sequence", "tuple", "Tuple", "set", "Set"})
_DICT_NAMES = frozenset({"dict", "Dict", "Mapping"})
_OPTIONAL_NAMES = frozenset({"Optional"})
_UNION_NAMES = frozenset({"Union"})
_NULL_SCHEMA: dict[str, Any] = {"type": "null"}
# Marks a default that is an expression rather than a literal.
_NO_LITERAL = object()


class FlowInspectionError(ValueError):
    """Raised when a flow source cannot be parsed or lacks the flow function."""


@dataclass(frozen=True, slots=True)
class FlowSignature:
    """What Prefect records about a flow: its name and its parameter schema."""

    flow_name: str
    parameter_schema: dict[str, Any]


def inspect_flow_source(source: str, flow_function_name: str) -> FlowSignature:
    """Return the Prefect flow name and parameter schema of a top-level flow function.

    Raises:
        FlowInspectionError: The source does not parse, or has no top-level function
            named ``flow_function_name``.

    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise FlowInspectionError(f"Python syntax error in flow source: {exc}") from exc

    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name == flow_function_name
        ):
            return FlowSignature(
                flow_name=_flow_name(node),
                parameter_schema=_parameter_schema(node.args),
            )
    raise FlowInspectionError(f"Flow function '{flow_function_name}' not found in flow source")


def _flow_name(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """The literal ``name=`` of the flow decorator, or Prefect's default for the function."""
    for decorator in node.decorator_list:
        if not (isinstance(decorator, ast.Call) and is_flow_decorator(decorator)):
            continue
        for keyword in decorator.keywords:
            if (
                keyword.arg == "name"
                and isinstance(keyword.value, ast.Constant)
                and isinstance(keyword.value.value, str)
                and keyword.value.value != ""
            ):
                return keyword.value.value
    return node.name.replace("_", "-")


def _parameter_schema(arguments: ast.arguments) -> dict[str, Any]:
    """The OpenAPI schema of a signature's parameters, in the shape Prefect records."""
    positional = [*arguments.posonlyargs, *arguments.args]
    # Defaults align with the last positional parameters; keyword-only ones pair one to one.
    padded: list[ast.expr | None] = [None] * (len(positional) - len(arguments.defaults))
    params: list[tuple[ast.arg, ast.expr | None]] = [
        *zip(positional, [*padded, *arguments.defaults], strict=True),
        *zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True),
    ]

    properties: dict[str, Any] = {}
    required: list[str] = []
    for position, (arg, default) in enumerate(params):
        prop: dict[str, Any] = {"position": position, "title": arg.arg}
        prop.update(_annotation_schema(arg.annotation))
        if default is None:
            required.append(arg.arg)
        else:
            literal = _literal(default)
            if literal is not _NO_LITERAL:
                prop["default"] = literal
        properties[arg.arg] = prop

    schema: dict[str, Any] = {"title": "Parameters", "type": "object", "properties": properties}
    if required:
        schema["required"] = required
    schema["definitions"] = {}
    return schema


def _literal(node: ast.expr) -> object:
    """The JSON value of a literal default, or ``_NO_LITERAL`` when it has none.

    An expression has none, and neither does a literal JSON cannot carry (bytes, complex,
    a non-finite float, a dict with non-string keys). Tuples and sets become lists, as
    Pydantic serializes them; a set is sorted so the recorded schema is deterministic.
    """
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _NO_LITERAL
    return _json_value(value)


def _json_value(value: object) -> object:
    """``value`` as JSON-serializable data, or ``_NO_LITERAL`` when it cannot be one."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else _NO_LITERAL
    if isinstance(value, set | frozenset):
        try:
            value = sorted(value)
        except TypeError:
            value = sorted(value, key=repr)
    if isinstance(value, list | tuple):
        items = [_json_value(item) for item in value]
        return _NO_LITERAL if any(item is _NO_LITERAL for item in items) else items
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            return _NO_LITERAL
        entries = {key: _json_value(item) for key, item in value.items()}
        return _NO_LITERAL if any(item is _NO_LITERAL for item in entries.values()) else entries
    return _NO_LITERAL


def _annotation_schema(node: ast.expr | None) -> dict[str, Any]:
    """The JSON schema of a simple annotation; ``{}`` (any type) for anything else."""
    if node is None:
        return {}
    if isinstance(node, ast.Constant):
        if node.value is None:
            return dict(_NULL_SCHEMA)
        if isinstance(node.value, str):
            try:
                parsed = ast.parse(node.value, mode="eval")
            except SyntaxError:
                return {}
            return _annotation_schema(parsed.body)
        return {}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _union_schema(_flatten_bitor(node))

    name = _type_name(node.value if isinstance(node, ast.Subscript) else node)
    if name is None:
        return {}
    if not isinstance(node, ast.Subscript):
        return _bare_schema(name)

    args = _subscript_args(node.slice)
    if name in _OPTIONAL_NAMES and len(args) == 1:
        return _union_schema([args[0], ast.Constant(value=None)])
    if name in _UNION_NAMES:
        return _union_schema(args)
    if name in _LIST_NAMES:
        items = _annotation_schema(args[0]) if len(args) >= 1 else {}
        return {"items": items, "type": "array"}
    if name in _DICT_NAMES:
        values = _annotation_schema(args[1]) if len(args) > 1 else {}
        return {"additionalProperties": values or True, "type": "object"}
    return _bare_schema(name)


def _bare_schema(name: str) -> dict[str, Any]:
    if name in _SCALAR_TYPES:
        return {"type": _SCALAR_TYPES[name]}
    if name in _LIST_NAMES:
        return {"items": {}, "type": "array"}
    if name in _DICT_NAMES:
        return {"additionalProperties": True, "type": "object"}
    if name == "None":
        return dict(_NULL_SCHEMA)
    return {}


def _union_schema(members: list[ast.expr]) -> dict[str, Any]:
    schemas = [_annotation_schema(member) for member in members]
    if any(schema == {} for schema in schemas):
        return {}
    return {"anyOf": schemas}


def _flatten_bitor(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return [*_flatten_bitor(node.left), *_flatten_bitor(node.right)]
    return [node]


def _subscript_args(node: ast.expr) -> list[ast.expr]:
    return list(node.elts) if isinstance(node, ast.Tuple) else [node]


def _type_name(node: ast.expr) -> str | None:
    """``str`` for ``str``, ``Optional`` for ``typing.Optional``; ``None`` otherwise."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None
