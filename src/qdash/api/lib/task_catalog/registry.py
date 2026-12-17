"""Read shared parameter definitions that task modules import, without importing them.

A backend may keep its calibration parameters in a registry module of
``name = ParameterDef(...)`` assignments, such as
``qdash_qubex.tasks.params``. A task module that imports such a
module with ``from <package> import <module> [as <alias>]`` can then reference
``<alias>.<name>`` inside ``inputs(...)`` and ``outputs(...)``.

``collect_parameter_namespaces`` returns, for each alias, the definitions its module
declares. A definition is read only when every argument of its ``ParameterDef`` call
is a literal, and ``unit`` is ``Unit.<MEMBER>`` or a unit label string literal, such as
``"mV"``, that ``normalize_unit_label`` accepts. Modules are located
and parsed through ``ConstantCollector``, so the same import roots and confinement
apply and nothing is imported or executed.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk import Unit, normalize_unit_label

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.api.lib.task_catalog.constants import ConstantCollector

ParameterDefinitions = dict[str, dict[str, object]]
ParameterNamespaces = dict[str, ParameterDefinitions]

PARAMETER_DEF_CLASS: Final = "ParameterDef"
PARAMETER_DEF_FIELDS: Final = ("name", "unit", "description", "value_type")
_LITERAL_ERRORS: Final = (ValueError, TypeError, SyntaxError, MemoryError, RecursionError)


def read_parameter_definitions(module: ast.Module) -> ParameterDefinitions:
    """Return the ``ParameterDef`` assignments of a module, keyed by attribute name.

    Each value carries ``name``, ``unit`` (the unit string), and ``description``, plus
    ``value_type`` when the call declares one.
    """
    definitions: ParameterDefinitions = {}
    for node in module.body:
        target, value = _assignment(node)
        if target is None or not isinstance(value, ast.Call):
            continue
        definition = _parameter_def(value)
        if definition is not None:
            definitions[target] = definition
    return definitions


def collect_parameter_namespaces(
    module: ast.Module, origin: Path | None, collector: ConstantCollector
) -> ParameterNamespaces:
    """Return the parameter definitions each imported module alias provides."""
    namespaces: ParameterNamespaces = {}
    for node in module.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        for alias in node.names:
            submodule = alias.name if node.module is None else f"{node.module}.{alias.name}"
            path = collector.resolve_import(
                ast.ImportFrom(module=submodule, names=[], level=node.level), origin
            )
            if path is None:
                continue
            parsed = collector.parse_module(path)
            definitions = read_parameter_definitions(parsed) if parsed is not None else {}
            if definitions:
                namespaces[alias.asname or alias.name] = definitions
    return namespaces


def _assignment(node: ast.stmt) -> tuple[str | None, ast.expr | None]:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        return (target.id, node.value) if isinstance(target, ast.Name) else (None, None)
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id, node.value
    return None, None


def _parameter_def(node: ast.Call) -> dict[str, object] | None:
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    if name != PARAMETER_DEF_CLASS or len(node.args) > len(PARAMETER_DEF_FIELDS):
        return None
    arguments: dict[str, ast.expr] = dict(zip(PARAMETER_DEF_FIELDS, node.args, strict=False))
    for keyword in node.keywords:
        if keyword.arg is None or keyword.arg not in PARAMETER_DEF_FIELDS:
            return None
        arguments[keyword.arg] = keyword.value
    unit_node = arguments.pop("unit", None)
    unit = None if unit_node is None else unit_label(unit_node)
    if unit is None:
        return None
    definition: dict[str, object] = {"unit": unit}
    for field_name, value_node in arguments.items():
        try:
            value = ast.literal_eval(value_node)
        except _LITERAL_ERRORS:
            return None
        if not isinstance(value, str):
            return None
        definition[field_name] = value
    if "name" not in definition or "description" not in definition:
        return None
    return definition


def unit_member(node: ast.Attribute) -> Unit | None:
    """Return the ``Unit`` member a ``Unit.<MEMBER>`` expression names, if any."""
    if not isinstance(node.value, ast.Name) or node.value.id != Unit.__name__:
        return None
    return Unit.__members__.get(node.attr)


def unit_label(node: ast.expr) -> str | None:
    """Return the unit string a ``Unit.<MEMBER>`` or unit label literal publishes, if any.

    A literal is normalized as the SDK normalizes it at run time, so ``"us"`` publishes
    ``"μs"``; a literal the SDK rejects gives ``None``.
    """
    if isinstance(node, ast.Attribute):
        member = unit_member(node)
        return None if member is None else member.value
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return None
    try:
        return str(normalize_unit_label(node.value))
    except ValueError:
        return None
