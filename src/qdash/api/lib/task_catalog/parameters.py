"""Read task parameter declarations from their AST without importing workflow code.

A task declares parameters as a dict display whose values are spec constructor
calls, for example ``{"frequency": InputParameterSpec.required_database(unit="GHz")}``.
Only the forms below are understood; anything else is skipped:

- ``"name": None`` declares a database dependency with no metadata.
- ``"name": <Spec>.<factory>(...)`` applies the factory defaults in
  ``FACTORY_METADATA`` and then the literal keyword arguments in
  ``METADATA_KEYS``. ``default=`` is published as ``default_value``.
- ``"name": <helper>(...)`` starts from the metadata a backend plugin's parameter
  helpers give the bare-named ``helper`` (see ``parameter_helpers``), or from nothing,
  and then applies the literal keyword arguments in ``METADATA_KEYS``.
- ``**<helper>(...)`` expands to the entries the plugin parameter helpers give the
  bare-named ``helper`` and its literal keyword arguments. An unknown helper, or a call
  with positional, ``**``, or non-literal arguments, expands to nothing.
- ``unit=Unit.<MEMBER>`` publishes the value of that ``qdash.plugin_sdk.Unit`` member, and
  a string literal is normalized with ``normalize_unit_label``: ``unit="us"`` publishes
  ``"μs"``, ``unit="dBm"`` publishes ``"dBm"``, and a label the SDK rejects is omitted.
- ``inputs(...)`` and ``outputs(...)`` calls (``qdash.plugin_sdk``) are
  read like the dict displays they return. Their entries are keyword values of the
  forms above, ``**<helper>(...)`` expansions, or a shared definition
  ``<alias>.<name>`` from a registry module (see ``registry``), optionally followed by
  modifiers. A definition publishes its ``unit``, ``description``, and a declared
  ``value_type``. As an input it is ``database_required`` unless ``.optional(...)`` or
  ``.or_default(default, ...)`` says otherwise, and under a keyword other than its
  name it publishes ``parameter_name``. ``.role(...)`` publishes ``qid_role``,
  ``.with_description(...)`` replaces ``description``, and the keyword arguments of
  ``.required``, ``.optional``, and ``.or_default`` are read like spec keywords. An
  input with any other modifier, such as an output-only one, is skipped.

Keyword values are read with ``ast.literal_eval`` and, failing that, with the
restricted evaluator in ``expressions`` against the module constants. A value
that cannot be read statically, or that fails ``validate_value`` (a non-finite or
oversized number anywhere in it, including dict keys and values), is omitted. The
same holds for the metadata a parameter helper gives, and a key outside ``METADATA_KEYS``
is dropped from it.

Each function takes the ``helpers`` to read helper calls with; ``None`` asks the parameter
helpers of the installed backend plugins.
"""

from __future__ import annotations

import ast
import contextlib
from typing import TYPE_CHECKING, Final, TypeGuard

from qdash.api.lib.task_catalog.expressions import (
    EVALUATION_ERRORS,
    evaluate_expression,
    validate_value,
)
from qdash.api.lib.task_catalog.parameter_helpers import (
    ParameterHelpers,
    installed_parameter_helpers,
)
from qdash.api.lib.task_catalog.registry import unit_label
from qdash.plugin_sdk import InputOverrides

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.api.lib.task_catalog.registry import ParameterNamespaces

ParameterMetadata = dict[str, dict[str, object]]

_LITERAL_ERRORS: Final = (ValueError, TypeError, MemoryError, RecursionError)
INPUTS_BUILDER: Final = "inputs"
OUTPUTS_BUILDER: Final = "outputs"
INPUT_OVERRIDE_KEYS: Final = InputOverrides.__optional_keys__
SPEC_CLASS_SUFFIX: Final = "ParameterSpec"
_SHARED_MODIFIER_FIELDS: Final[dict[str, str]] = {
    "role": "qid_role",
    "with_description": "description",
}
_INPUT_RESOLUTION_MODIFIERS: Final[dict[str, str]] = {
    "required": "database_required",
    "optional": "database_optional",
    "or_default": "database_or_default",
}

FACTORY_METADATA: Final[dict[str, dict[str, object]]] = {
    "required_database": {
        "resolution": "database_required",
        "user_override": "allowed",
        "default_value": None,
    },
    "database_optional": {
        "resolution": "database_optional",
        "user_override": "allowed",
        "default_value": None,
    },
    "database_or_default": {
        "resolution": "database_or_default",
        "user_override": "allowed",
    },
    "default_only": {
        "resolution": "default_only",
        "user_override": "allowed",
    },
}
METADATA_KEYS: Final = frozenset(
    {
        "unit",
        "value_type",
        "value",
        "description",
        "resolution",
        "user_override",
        "default_value",
        "source",
        "required",
        "parameter_name",
        "parameter_aliases",
        "fallback_parameter_names",
        "qid_role",
        "greater_than",
        "less_than",
        "greater_than_or_equal",
        "less_than_or_equal",
        "ui_group",
        "ui_group_collapsed",
        "invalidates_outputs",
    }
)


def extract_parameter_names(
    node: ast.expr | None, namespaces: ParameterNamespaces | None = None
) -> list[str]:
    """Return the keys of a parameter dict display or ``outputs(...)`` call, in order."""
    if isinstance(node, ast.Dict):
        return [
            key.value
            for key in node.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        ]
    if not _is_builder_call(node, OUTPUTS_BUILDER):
        return []
    names: list[str] = []
    for argument in node.args:
        reference = _definition_reference(argument, namespaces or {})
        if reference is not None:
            names.append(str(reference[0]["name"]))
    names.extend(keyword.arg for keyword in node.keywords if keyword.arg is not None)
    return names


def extract_run_parameters(
    node: ast.expr | None,
    constants: Mapping[str, object] | None = None,
    namespaces: ParameterNamespaces | None = None,
    helpers: ParameterHelpers | None = None,
) -> ParameterMetadata:
    """Return run parameter metadata, publishing ``default_value`` as ``value``."""
    parameters = extract_parameter_metadata(node, constants, namespaces, helpers)
    for metadata in parameters.values():
        if "default_value" in metadata:
            metadata["value"] = metadata.pop("default_value")
    return parameters


def extract_parameter_metadata(
    node: ast.expr | None,
    constants: Mapping[str, object] | None = None,
    namespaces: ParameterNamespaces | None = None,
    helpers: ParameterHelpers | None = None,
) -> ParameterMetadata:
    """Return input parameter metadata declared by a dict display or ``inputs(...)`` call."""
    namespace = constants or {}
    parameters: ParameterMetadata = {}
    if not isinstance(node, ast.Dict) and not _is_builder_call(node, INPUTS_BUILDER):
        return parameters
    helpers = installed_parameter_helpers() if helpers is None else helpers
    if isinstance(node, ast.Dict):
        for key_node, value_node in zip(node.keys, node.values, strict=True):
            if key_node is None:
                parameters.update(expand_helper_call(value_node, helpers))
            elif isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                metadata = _parameter_entry(value_node, namespace, helpers)
                if metadata is not None:
                    parameters[key_node.value] = metadata
        return parameters
    definitions = namespaces or {}
    for argument in node.args:
        reference = _definition_reference(argument, definitions)
        if reference is None:
            continue
        name = str(reference[0]["name"])
        metadata = _input_from_definition(name, reference, namespace)
        if metadata is not None:
            parameters[name] = metadata
    for keyword in node.keywords:
        if keyword.arg is None:
            parameters.update(expand_helper_call(keyword.value, helpers))
            continue
        if _is_spec_factory_call(keyword.value) or _reference_chain(keyword.value)[0] is None:
            metadata = _parameter_entry(keyword.value, namespace, helpers)
        else:
            # An unresolved ``<alias>.<name>`` reference is skipped, not read as a spec call.
            reference = _definition_reference(keyword.value, definitions)
            metadata = (
                None
                if reference is None
                else _input_from_definition(keyword.arg, reference, namespace)
            )
        if metadata is not None:
            parameters[keyword.arg] = metadata
    return parameters


def _is_builder_call(node: ast.expr | None, builder: str) -> TypeGuard[ast.Call]:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == builder) or (
        isinstance(func, ast.Attribute) and func.attr == builder
    )


Reference = tuple[dict[str, object], list[ast.Call]]


def _is_spec_factory_call(node: ast.expr) -> bool:
    """Return whether ``node`` calls a spec factory, such as ``task.InputParameterSpec.default_only``.

    A qualified spec class otherwise has the ``<alias>.<name>.<modifier>(...)`` shape of a
    registry reference.
    """
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr not in FACTORY_METADATA:
        return False
    owner = node.func.value
    if isinstance(owner, ast.Name):
        return owner.id.endswith(SPEC_CLASS_SUFFIX)
    return isinstance(owner, ast.Attribute) and owner.attr.endswith(SPEC_CLASS_SUFFIX)


def _reference_chain(node: ast.expr) -> tuple[ast.Attribute | None, list[ast.Call]]:
    """Split ``<alias>.<name>.<modifier>(...)...`` into its target and modifier calls."""
    modifiers: list[ast.Call] = []
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        modifiers.append(node)
        node = node.func.value
    if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
        return None, []
    modifiers.reverse()
    return node, modifiers


def _lookup(target: ast.Attribute, namespaces: ParameterNamespaces) -> dict[str, object] | None:
    alias = target.value.id if isinstance(target.value, ast.Name) else ""
    return namespaces.get(alias, {}).get(target.attr)


def _definition_reference(node: ast.expr, namespaces: ParameterNamespaces) -> Reference | None:
    """Return the definition ``<alias>.<name>`` names and the modifier calls applied to it."""
    target, modifiers = _reference_chain(node)
    definition = None if target is None else _lookup(target, namespaces)
    return None if definition is None else (definition, modifiers)


def _input_from_definition(
    key: str, reference: Reference, namespace: Mapping[str, object]
) -> dict[str, object] | None:
    definition, modifiers = reference
    metadata: dict[str, object] = {
        **FACTORY_METADATA["required_database"],
        "unit": definition["unit"],
        "description": definition["description"],
    }
    if "value_type" in definition:
        metadata["value_type"] = definition["value_type"]
    for call in modifiers:
        method = call.func.attr if isinstance(call.func, ast.Attribute) else ""
        if method in _INPUT_RESOLUTION_MODIFIERS:
            if not _apply_resolution(metadata, method, call, namespace):
                return None
        elif method in _SHARED_MODIFIER_FIELDS:
            field = _SHARED_MODIFIER_FIELDS[method]
            value = _single_argument(call, field)
            if value is None:
                return None
            _apply_keyword(metadata, ast.keyword(arg=field, value=value), namespace)
        else:
            return None
    if key != definition["name"]:
        metadata["parameter_name"] = definition["name"]
    return metadata


def _single_argument(call: ast.Call, keyword: str) -> ast.expr | None:
    """Return the one argument of ``call``, passed positionally or as ``keyword``."""
    if len(call.args) == 1 and not call.keywords:
        return call.args[0]
    if not call.args and len(call.keywords) == 1 and call.keywords[0].arg == keyword:
        return call.keywords[0].value
    return None


def _apply_resolution(
    metadata: dict[str, object], method: str, call: ast.Call, namespace: Mapping[str, object]
) -> bool:
    keywords = {keyword.arg for keyword in call.keywords}
    if method == "or_default":
        if len(call.args) + ("default" in keywords) != 1:
            return False
    elif call.args or "default" in keywords:
        return False
    if not keywords <= INPUT_OVERRIDE_KEYS | {"default"}:
        return False
    metadata["resolution"] = _INPUT_RESOLUTION_MODIFIERS[method]
    if method == "or_default":
        # An unreadable fallback is omitted, as for ``database_or_default`` dict entries.
        metadata.pop("default_value", None)
    else:
        metadata["default_value"] = None
    if call.args:
        _apply_keyword(metadata, ast.keyword(arg="default", value=call.args[0]), namespace)
    for keyword in call.keywords:
        _apply_keyword(metadata, keyword, namespace)
    return True


def expand_helper_call(node: ast.expr, helpers: ParameterHelpers) -> ParameterMetadata:
    """Expand ``**<helper>(...)`` with its literal keyword arguments through ``helpers``."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.args:
        return {}
    options: dict[str, object] = {}
    for keyword in node.keywords:
        if keyword.arg is None:
            return {}
        try:
            options[keyword.arg] = ast.literal_eval(keyword.value)
        except _LITERAL_ERRORS:
            return {}
    return {
        name: _helper_metadata(metadata)
        for name, metadata in helpers.expand(node.func.id, options).items()
    }


def _helper_metadata(metadata: Mapping[str, object]) -> dict[str, object]:
    """Keep the ``METADATA_KEYS`` of a helper's metadata whose values pass ``validate_value``."""
    kept: dict[str, object] = {}
    for key, value in metadata.items():
        if key in METADATA_KEYS:
            with contextlib.suppress(ValueError):
                kept[key] = validate_value(value)
    return kept


def _parameter_entry(
    node: ast.expr, namespace: Mapping[str, object], helpers: ParameterHelpers
) -> dict[str, object] | None:
    if isinstance(node, ast.Constant) and node.value is None:
        # ``None`` declares a calibration dependency whose value is populated
        # from the database during preprocessing.
        return {}
    if not isinstance(node, ast.Call):
        return None
    metadata = _constructor_defaults(node.func, helpers)
    for keyword in node.keywords:
        _apply_keyword(metadata, keyword, namespace)
    return metadata


def _constructor_defaults(func: ast.expr, helpers: ParameterHelpers) -> dict[str, object]:
    if isinstance(func, ast.Name):
        defaults = helpers.value_defaults(func.id)
        return {} if defaults is None else _helper_metadata(defaults)
    if isinstance(func, ast.Attribute):
        return dict(FACTORY_METADATA.get(func.attr, {}))
    return {}


def _unit_value(node: ast.expr, namespace: Mapping[str, object]) -> str | None:
    """Return the normalized unit a ``unit=`` keyword publishes, or ``None`` to omit it."""
    if isinstance(node, (ast.Attribute, ast.Constant)):
        return unit_label(node)
    value: object = None
    with contextlib.suppress(*EVALUATION_ERRORS):
        value = evaluate_expression(node, namespace)
    if not isinstance(value, str):
        return None
    return unit_label(ast.Constant(value))


def _apply_keyword(
    metadata: dict[str, object], keyword: ast.keyword, namespace: Mapping[str, object]
) -> None:
    metadata_key = "default_value" if keyword.arg == "default" else keyword.arg
    if metadata_key is None or metadata_key not in METADATA_KEYS:
        return
    if metadata_key == "unit":
        unit = _unit_value(keyword.value, namespace)
        if unit is not None:
            metadata[metadata_key] = unit
        return
    try:
        value = ast.literal_eval(keyword.value)
    except _LITERAL_ERRORS:
        with contextlib.suppress(*EVALUATION_ERRORS):
            metadata[metadata_key] = evaluate_expression(keyword.value, namespace)
        return
    with contextlib.suppress(ValueError):
        metadata[metadata_key] = validate_value(value)
