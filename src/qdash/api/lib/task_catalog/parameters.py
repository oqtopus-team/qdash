"""Read task parameter declarations from their AST without importing workflow code.

A task declares parameters as a dict display whose values are spec constructor
calls, for example ``{"frequency": InputParameterSpec.required_database(unit="GHz")}``.
Only the forms below are understood; anything else is skipped:

- ``"name": None`` declares a database dependency with no metadata.
- ``"name": <Spec>.<factory>(...)`` applies the factory defaults in
  ``FACTORY_METADATA`` and then the literal keyword arguments in
  ``METADATA_KEYS``. ``default=`` is published as ``default_value``.
- ``"name": helper()`` calls a function, such as Qubex's
  ``readout_duration_run_parameter()``, that takes no arguments and only returns one of
  these forms. The returned form is read with the constants of the helper's module, which
  ``HelperResolver`` locates (see ``symbols``). An unresolved helper publishes its keyword
  arguments only.
- ``**required_rabi_normalization_inputs(prefix=..., qid_role=...)`` expands to
  the Rabi normalization inputs in ``RABI_NORMALIZATION_INPUT_UNITS``.
- ``unit=Unit.<MEMBER>`` publishes the value of that ``qdash.plugin_sdk.Unit`` member, and
  a string literal is normalized with ``normalize_unit_label``: ``unit="us"`` publishes
  ``"μs"``, ``unit="dBm"`` publishes ``"dBm"``, and a label the SDK rejects is omitted.
- ``inputs(...)`` and ``outputs(...)`` calls (``qdash.plugin_sdk``) are
  read like the dict displays they return. Their entries are keyword values of the
  forms above, ``**required_rabi_normalization_inputs(...)``, or a shared definition
  ``<alias>.<name>`` from a registry module (see ``registry``), optionally followed by
  modifiers. A definition publishes its ``unit``, ``description``, and a declared
  ``value_type``. As an input it is ``database_required`` unless ``.optional(...)`` or
  ``.or_default(default, ...)`` says otherwise, and under a keyword other than its
  name it publishes ``parameter_name``. ``.role(...)`` publishes ``qid_role``,
  ``.with_description(...)`` replaces ``description``, and the keyword arguments of
  ``.required``, ``.optional``, and ``.or_default`` are read like spec keywords. An
  input with any other modifier, such as an output-only one, is skipped.

A run parameter may also be a class attribute assigned a ``qdash.plugin_sdk`` factory
call, such as ``count = int_param(default=1024, description="...")``; see
``extract_run_param``. Its ``default``, ``unit``, and ``description`` keywords are read
like spec keywords, ``sweep_param`` publishes its required ``value_type`` keyword (its
``dtype`` only changes how a task reads the points, so it is not published), and a string
literal ``name=`` replaces the attribute name.

Keyword values are read with ``ast.literal_eval`` and, failing that, with the
restricted evaluator in ``expressions`` against the module constants. A value
that cannot be read statically, or that fails ``validate_value`` (a non-finite or
oversized number anywhere in it, including dict keys and values), is omitted.
"""

from __future__ import annotations

import ast
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol, TypeGuard

from qdash.api.lib.task_catalog.expressions import (
    EVALUATION_ERRORS,
    evaluate_expression,
    validate_value,
)
from qdash.api.lib.task_catalog.registry import unit_label
from qdash.plugin_sdk import InputOverrides, Unit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.api.lib.task_catalog.registry import ParameterNamespaces

ParameterMetadata = dict[str, dict[str, object]]


@dataclass(frozen=True)
class HelperCall:
    """What a helper call returns, read where the helper is defined."""

    expression: ast.expr
    # The constants of the helper's module, which the expression may reference.
    constants: Mapping[str, object]
    # Resolves the helper calls the expression makes, from the helper's module.
    helpers: HelperResolver


class HelperResolver(Protocol):
    """Locate the helper function a call makes; ``None`` when it is not a readable helper."""

    def __call__(self, call: ast.Call) -> HelperCall | None:
        """Return what ``call`` returns, or ``None``."""
        ...


RABI_NORMALIZATION_INPUT_UNITS: Final[dict[str, Unit]] = {
    "control_amplitude": Unit.au,
    "rabi_amplitude": Unit.au,
    "rabi_phase": Unit.au,
    "rabi_offset": Unit.au,
    "rabi_angle": Unit.rad,
    "rabi_noise": Unit.au,
    "rabi_distance": Unit.au,
    "rabi_reference_phase": Unit.au,
    "rabi_r2": Unit.none,
    "maximum_rabi_frequency": Unit.MHz_per_au,
}
_LITERAL_ERRORS: Final = (ValueError, TypeError, MemoryError, RecursionError)
RABI_NORMALIZATION_HELPER: Final = "required_rabi_normalization_inputs"
# How many helper calls a declaration may go through before it is left unread.
MAX_HELPER_DEPTH: Final = 8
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

# The ``qdash.plugin_sdk.run_params`` factories, each with the metadata it declares before its
# keyword arguments apply. ``unit`` and ``description`` default as in the factories.
RUN_PARAM_FACTORIES: Final[dict[str, dict[str, object]]] = {
    "int_param": {"value_type": "int"},
    "float_param": {"value_type": "float"},
    "optional_float_param": {"value_type": "float", "default_value": None},
    "bool_param": {"value_type": "bool"},
    "str_param": {"value_type": "str"},
    # ``sweep_param`` has no default ``value_type``: the call must name its constructor.
    "sweep_param": {},
    "float_list_param": {"value_type": "list", "default_value": ()},
}
SWEEP_RUN_PARAM_FACTORY: Final = "sweep_param"
_SWEEP_RUN_PARAM_VALUE_TYPES: Final = frozenset({"np.linspace", "np.logspace", "np.arange"})
_RUN_PARAM_KEYWORDS: Final = frozenset({"default", "unit", "description"})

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
    helpers: HelperResolver | None = None,
) -> ParameterMetadata:
    """Return run parameter metadata, publishing ``default_value`` as ``value``."""
    parameters = extract_parameter_metadata(node, constants, namespaces, helpers)
    for metadata in parameters.values():
        if "default_value" in metadata:
            metadata["value"] = metadata.pop("default_value")
    return parameters


def extract_run_param(
    node: ast.expr | None, constants: Mapping[str, object] | None = None
) -> tuple[str | None, dict[str, object]] | None:
    """Read a ``RunParam`` factory call, such as ``int_param(default=3, unit=Unit.ns)``.

    Returns the ``name=`` the call passes (``None`` when the attribute name is used) and
    the run parameter metadata, ``default`` published as ``value``, or ``None`` when
    ``node`` is not a factory call taking keyword arguments only, or is a ``sweep_param``
    call without a ``value_type`` that names a sweep constructor. A default that cannot be
    read statically is omitted, as for a ``run_spec`` entry.
    """
    if not isinstance(node, ast.Call) or node.args:
        return None
    func = node.func
    factory = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    if factory not in RUN_PARAM_FACTORIES:
        return None
    namespace = constants or {}
    metadata: dict[str, object] = {
        "unit": Unit.none.value,
        "description": "",
        **RUN_PARAM_FACTORIES[factory],
    }
    name: str | None = None
    for keyword in node.keywords:
        if keyword.arg == "name":
            value = keyword.value
            if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                return None
            name = value.value
        elif keyword.arg in _RUN_PARAM_KEYWORDS or (
            keyword.arg == "value_type" and factory == SWEEP_RUN_PARAM_FACTORY
        ):
            if keyword.arg == "default":
                metadata.pop("default_value", None)
            apply_keyword(metadata, keyword, namespace)
    if factory == SWEEP_RUN_PARAM_FACTORY:
        value_type = metadata.get("value_type")
        # The SDK refuses a sweep without a readable constructor, so it declares nothing. A
        # non-string value, such as a list, is checked first because it is not hashable.
        if not isinstance(value_type, str) or value_type not in _SWEEP_RUN_PARAM_VALUE_TYPES:
            return None
    default = metadata.get("default_value")
    if factory == "float_list_param" and isinstance(default, list):
        # The factory stores the sequence it is given as a tuple.
        metadata["default_value"] = tuple(default)
    if "default_value" in metadata:
        metadata["value"] = metadata.pop("default_value")
    return name, metadata


def extract_parameter_metadata(
    node: ast.expr | None,
    constants: Mapping[str, object] | None = None,
    namespaces: ParameterNamespaces | None = None,
    helpers: HelperResolver | None = None,
) -> ParameterMetadata:
    """Return input parameter metadata declared by a dict display or ``inputs(...)`` call."""
    namespace = constants or {}
    parameters: ParameterMetadata = {}
    if isinstance(node, ast.Dict):
        for key_node, value_node in zip(node.keys, node.values, strict=True):
            if key_node is None:
                parameters.update(expand_rabi_normalization_inputs(value_node))
            elif isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                metadata = _parameter_entry(value_node, namespace, helpers)
                if metadata is not None:
                    parameters[key_node.value] = metadata
        return parameters
    if not _is_builder_call(node, INPUTS_BUILDER):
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
            parameters.update(expand_rabi_normalization_inputs(keyword.value))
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
            apply_keyword(metadata, ast.keyword(arg=field, value=value), namespace)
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
        apply_keyword(metadata, ast.keyword(arg="default", value=call.args[0]), namespace)
    for keyword in call.keywords:
        apply_keyword(metadata, keyword, namespace)
    return True


def expand_rabi_normalization_inputs(node: ast.expr) -> ParameterMetadata:
    """Expand ``**required_rabi_normalization_inputs(...)`` with literal string options."""
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != RABI_NORMALIZATION_HELPER
        or node.args
    ):
        return {}
    options = _rabi_options(node.keywords)
    if options is None:
        return {}
    return {
        f"{options['prefix']}{name}": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "parameter_name": name,
            "qid_role": options["qid_role"],
            "unit": unit.value,
            "ui_group": "Rabi normalization",
            "ui_group_collapsed": True,
        }
        for name, unit in RABI_NORMALIZATION_INPUT_UNITS.items()
    }


def _rabi_options(keywords: list[ast.keyword]) -> dict[str, str] | None:
    options = {"prefix": "", "qid_role": "self"}
    for keyword in keywords:
        if keyword.arg is None or keyword.arg not in options:
            return None
        try:
            value = ast.literal_eval(keyword.value)
        except _LITERAL_ERRORS:
            return None
        if not isinstance(value, str):
            return None
        options[keyword.arg] = value
    return options


def _parameter_entry(
    node: ast.expr,
    namespace: Mapping[str, object],
    helpers: HelperResolver | None = None,
    depth: int = 0,
) -> dict[str, object] | None:
    if isinstance(node, ast.Constant) and node.value is None:
        # ``None`` declares a calibration dependency whose value is populated
        # from the database during preprocessing.
        return {}
    if not isinstance(node, ast.Call):
        return None
    if (
        helpers is not None
        and depth < MAX_HELPER_DEPTH
        and not node.args
        and not node.keywords
        and not _is_spec_factory_call(node)
    ):
        helper = helpers(node)
        if helper is not None:
            return _parameter_entry(helper.expression, helper.constants, helper.helpers, depth + 1)
    metadata = _constructor_defaults(node.func)
    for keyword in node.keywords:
        apply_keyword(metadata, keyword, namespace)
    return metadata


def _constructor_defaults(func: ast.expr) -> dict[str, object]:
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


def apply_keyword(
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
