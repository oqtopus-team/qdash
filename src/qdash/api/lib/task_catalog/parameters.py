"""Read task parameter declarations from their AST without importing workflow code.

A task declares parameters as a dict display whose values are spec constructor
calls, for example ``{"frequency": InputParameterSpec.required_database(unit="GHz")}``.
Only the forms below are understood; anything else is skipped:

- ``"name": None`` declares a database dependency with no metadata.
- ``"name": <Spec>.<factory>(...)`` applies the factory defaults in
  ``FACTORY_METADATA`` and then the literal keyword arguments in
  ``METADATA_KEYS``. ``default=`` is published as ``default_value``.
- ``"name": readout_duration_run_parameter()`` publishes the shared readout
  duration parameter.
- ``**required_rabi_normalization_inputs(prefix=..., qid_role=...)`` expands to
  the Rabi normalization inputs in ``RABI_NORMALIZATION_INPUT_UNITS``.
- ``"name": <Spec>.from_shared("<shared>", ...)``, with the shared name given positionally
  or as ``name=``, publishes the unit, description, and value type of that
  ``qdash.common.parameters`` entry and then the keyword overrides.
  ``InputParameterSpec.from_shared`` also applies the ``required_database`` defaults
  unless ``resolution=`` names another one. An unknown shared name is skipped.
- ``unit=Unit.<MEMBER>`` publishes the value of that ``qdash.common.units.Unit`` member.

Keyword values are read with ``ast.literal_eval`` and, failing that, with the
restricted evaluator in ``expressions`` against the module constants. A value
that cannot be read statically, or that fails ``validate_value`` (a non-finite or
oversized number anywhere in it, including dict keys and values), is omitted.
"""

from __future__ import annotations

import ast
import contextlib
from typing import TYPE_CHECKING, Final

from qdash.api.lib.task_catalog.expressions import (
    EVALUATION_ERRORS,
    evaluate_expression,
    validate_value,
)
from qdash.common.config.calibration import DEFAULT_READOUT_DURATION
from qdash.common.parameters import SHARED_PARAMETERS
from qdash.common.units import Unit

if TYPE_CHECKING:
    from collections.abc import Mapping

ParameterMetadata = dict[str, dict[str, object]]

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
READOUT_DURATION_HELPER: Final = "readout_duration_run_parameter"
SHARED_FACTORY: Final = "from_shared"
SHARED_NAME_KEYWORD: Final = "name"
INPUT_SPEC_CLASS: Final = "InputParameterSpec"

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


def extract_parameter_names(node: ast.expr | None) -> list[str]:
    """Return the string keys of a parameter declaration dict, in order."""
    if not isinstance(node, ast.Dict):
        return []
    return [
        key.value
        for key in node.keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    ]


def extract_run_parameters(
    node: ast.expr | None, constants: Mapping[str, object] | None = None
) -> ParameterMetadata:
    """Return run parameter metadata, publishing ``default_value`` as ``value``."""
    parameters = extract_parameter_metadata(node, constants)
    for metadata in parameters.values():
        if "default_value" in metadata:
            metadata["value"] = metadata.pop("default_value")
    return parameters


def extract_parameter_metadata(
    node: ast.expr | None, constants: Mapping[str, object] | None = None
) -> ParameterMetadata:
    """Return input parameter metadata declared by a parameter dict display."""
    if not isinstance(node, ast.Dict):
        return {}
    namespace = constants or {}
    parameters: ParameterMetadata = {}
    for key_node, value_node in zip(node.keys, node.values, strict=True):
        if key_node is None:
            parameters.update(expand_rabi_normalization_inputs(value_node))
        elif isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
            metadata = _parameter_entry(value_node, namespace)
            if metadata is not None:
                parameters[key_node.value] = metadata
    return parameters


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


def _parameter_entry(node: ast.expr, namespace: Mapping[str, object]) -> dict[str, object] | None:
    if isinstance(node, ast.Constant) and node.value is None:
        # ``None`` declares a calibration dependency whose value is populated
        # from the database during preprocessing.
        return {}
    if not isinstance(node, ast.Call):
        return None
    shared: dict[str, object] | None = None
    if isinstance(node.func, ast.Attribute) and node.func.attr == SHARED_FACTORY:
        shared = _shared_defaults(node)
        if shared is None:
            return None
    metadata = dict(shared) if shared is not None else _constructor_defaults(node.func)
    for keyword in node.keywords:
        _apply_keyword(metadata, keyword, namespace)
    if shared is not None:
        # ``from_shared`` reads an explicit ``None`` as "use the registry value".
        for key in ("description", "value_type"):
            if metadata.get(key) is None:
                metadata[key] = shared[key]
    return metadata


def _constructor_defaults(func: ast.expr) -> dict[str, object]:
    if isinstance(func, ast.Name) and func.id == READOUT_DURATION_HELPER:
        return {
            "unit": Unit.ns.value,
            "value_type": "float",
            "default_value": DEFAULT_READOUT_DURATION,
            "description": "Readout pulse duration shared by the Qubex calibration session.",
        }
    if isinstance(func, ast.Attribute):
        return dict(FACTORY_METADATA.get(func.attr, {}))
    return {}


def _shared_defaults(node: ast.Call) -> dict[str, object] | None:
    """Return the metadata ``<Spec>.from_shared("<name>")`` declares before its keywords."""
    name_nodes = [
        *node.args,
        *(keyword.value for keyword in node.keywords if keyword.arg == SHARED_NAME_KEYWORD),
    ]
    if len(name_nodes) != 1:
        return None
    name_node = name_nodes[0]
    if not isinstance(name_node, ast.Constant) or not isinstance(name_node.value, str):
        return None
    parameter = SHARED_PARAMETERS.get(name_node.value)
    if parameter is None:
        return None
    metadata: dict[str, object] = {}
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == INPUT_SPEC_CLASS
    ):
        metadata.update(FACTORY_METADATA["required_database"])
    metadata["unit"] = parameter.unit.value
    metadata["description"] = parameter.description
    metadata["value_type"] = parameter.value_type
    return metadata


def _apply_keyword(
    metadata: dict[str, object], keyword: ast.keyword, namespace: Mapping[str, object]
) -> None:
    metadata_key = "default_value" if keyword.arg == "default" else keyword.arg
    if metadata_key is None or metadata_key not in METADATA_KEYS:
        return
    if metadata_key == "unit" and isinstance(keyword.value, ast.Attribute):
        unit = _unit_member(keyword.value)
        if unit is not None:
            metadata[metadata_key] = unit.value
        return
    try:
        value = ast.literal_eval(keyword.value)
    except _LITERAL_ERRORS:
        with contextlib.suppress(*EVALUATION_ERRORS):
            metadata[metadata_key] = evaluate_expression(keyword.value, namespace)
        return
    with contextlib.suppress(ValueError):
        metadata[metadata_key] = validate_value(value)


def _unit_member(node: ast.Attribute) -> Unit | None:
    """Return the ``Unit`` member a ``Unit.<MEMBER>`` expression names, if any."""
    if not isinstance(node.value, ast.Name) or node.value.id != Unit.__name__:
        return None
    return Unit.__members__.get(node.attr)
