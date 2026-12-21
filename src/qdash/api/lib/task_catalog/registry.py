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

The SDK's canonical definitions (``qdash.plugin_sdk.canonical_params``) are read from
``CANONICAL_PARAMETERS`` instead of a parsed file, so a registry module that re-exports
them with ``from qdash.plugin_sdk.canonical_params import <name> [as <alias>]``, and a
task module that imports ``from qdash.plugin_sdk import canonical_params [as <alias>]``,
resolve wherever the plugin lives. A task module may also reference a definition it
binds itself by bare name, as ``inputs(decay)`` after
``from qdash.plugin_sdk.canonical_params import t1 as decay``.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk import CANONICAL_PARAMETERS, Unit, normalize_unit_label

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from qdash.api.lib.task_catalog.constants import ConstantCollector

ParameterDefinitions = dict[str, dict[str, object]]
ParameterNamespaces = dict[str, ParameterDefinitions]

PARAMETER_DEF_CLASS: Final = "ParameterDef"
PARAMETER_DEF_FIELDS: Final = ("name", "unit", "description", "value_type")
CANONICAL_PARAMS_PACKAGE: Final = "qdash.plugin_sdk"
CANONICAL_PARAMS_SUBMODULE: Final = "canonical_params"
CANONICAL_PARAMS_MODULE: Final = f"{CANONICAL_PARAMS_PACKAGE}.{CANONICAL_PARAMS_SUBMODULE}"
_DEFAULT_VALUE_TYPE: Final = "float"
MODULE_DEFINITIONS: Final = ""
"""Namespace key of the definitions a module binds by bare name; never a valid alias."""
_LITERAL_ERRORS: Final = (ValueError, TypeError, SyntaxError, MemoryError, RecursionError)


def read_parameter_definitions(module: ast.Module) -> ParameterDefinitions:
    """Return the ``ParameterDef`` definitions a module binds, keyed by attribute name.

    Each value carries ``name``, ``unit`` (the unit string), and ``description``, plus
    ``value_type`` when the call declares one. A definition imported with
    ``from qdash.plugin_sdk.canonical_params import <name> [as <alias>]`` is read from
    ``CANONICAL_PARAMETERS`` under the bound name. Statements run in order, so a later
    statement that binds the same name to anything else removes the definition.
    """
    definitions: ParameterDefinitions = {}
    for node in module.body:
        _apply_definition(definitions, node)
    return definitions


def collect_parameter_namespaces(
    module: ast.Module, origin: Path | None, collector: ConstantCollector
) -> ParameterNamespaces:
    """Return the parameter definitions each imported module alias provides at module end.

    The definitions the module binds itself, such as a direct canonical import, are under
    :data:`MODULE_DEFINITIONS`. A later statement that binds an alias to anything else
    removes its namespace. :func:`iter_parameter_namespaces` gives the bindings each
    statement sees instead.
    """
    namespaces = _ModuleNamespaces(origin, collector)
    for node in module.body:
        namespaces.apply(node)
    return namespaces.snapshot()


def iter_parameter_namespaces(
    module: ast.Module, origin: Path | None, collector: ConstantCollector
) -> Iterator[tuple[ast.stmt, ParameterNamespaces]]:
    """Yield each top-level statement with the namespaces bound when it runs.

    A class body runs when its ``class`` statement does, so a name the module rebinds after
    the class still resolves inside it, and a name it binds later does not. Imported
    registry modules are read whole, as :func:`read_parameter_definitions` reads them.
    """
    namespaces = _ModuleNamespaces(origin, collector)
    for node in module.body:
        yield node, namespaces.snapshot()
        namespaces.apply(node)


class _ModuleNamespaces:
    """The parameter namespaces a module has bound so far, statement by statement."""

    def __init__(self, origin: Path | None, collector: ConstantCollector) -> None:
        self._origin = origin
        self._collector = collector
        self._aliases: ParameterNamespaces = {}
        self._own: ParameterDefinitions = {}

    def snapshot(self) -> ParameterNamespaces:
        namespaces = dict(self._aliases)
        if self._own:
            namespaces[MODULE_DEFINITIONS] = dict(self._own)
        return namespaces

    def apply(self, node: ast.stmt) -> None:
        _apply_definition(self._own, node)
        for name in bound_names(node):
            self._aliases.pop(name, None)
        if not isinstance(node, ast.ImportFrom):
            return
        for alias in node.names:
            bound = alias.asname or alias.name
            if node.level == 0 and (node.module, alias.name) == (
                CANONICAL_PARAMS_PACKAGE,
                CANONICAL_PARAMS_SUBMODULE,
            ):
                self._aliases[bound] = canonical_definitions()
                continue
            submodule = alias.name if node.module is None else f"{node.module}.{alias.name}"
            path = self._collector.resolve_import(
                ast.ImportFrom(module=submodule, names=[], level=node.level), self._origin
            )
            if path is None:
                continue
            parsed = self._collector.parse_module(path)
            definitions = read_parameter_definitions(parsed) if parsed is not None else {}
            if definitions:
                self._aliases[bound] = definitions


def _apply_definition(definitions: ParameterDefinitions, node: ast.stmt) -> None:
    """Update ``definitions`` with the bindings one top-level statement makes."""
    for name in bound_names(node):
        definitions.pop(name, None)
    if isinstance(node, ast.ImportFrom):
        definitions.update(_canonical_imports(node))
        return
    target, value = _assignment(node)
    if target is None or not isinstance(value, ast.Call):
        return
    definition = _parameter_def(value)
    if definition is not None:
        definitions[target] = definition


def bound_names(node: ast.stmt) -> set[str]:
    """Return the module-level names a statement binds or deletes.

    ``qdash_qubex.config.seed_import`` keeps a copy, since plugins cannot import
    ``qdash.api``; change both together.
    """
    if isinstance(node, ast.Import | ast.ImportFrom):
        return {
            alias.asname or alias.name.partition(".")[0]
            for alias in node.names
            if alias.name != "*"
        }
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {node.name}
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign | ast.Delete):
        targets = list(node.targets)
    elif isinstance(node, ast.AugAssign) or (
        isinstance(node, ast.AnnAssign) and node.value is not None
    ):
        targets = [node.target]
    return {
        target.id
        for root in targets
        for target in ast.walk(root)
        if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store | ast.Del)
    }


def canonical_definitions() -> ParameterDefinitions:
    """Return the SDK's canonical definitions, keyed by attribute name.

    Each is shaped as ``read_parameter_definitions`` reads the literal call, so
    ``value_type`` appears only when it is not the default.
    """
    return {name: _definition_of(name) for name in CANONICAL_PARAMETERS}


def _definition_of(name: str) -> dict[str, object]:
    parameter = CANONICAL_PARAMETERS[name]
    definition: dict[str, object] = {
        "name": parameter.name,
        "unit": str(parameter.unit),
        "description": parameter.description,
    }
    if parameter.value_type != _DEFAULT_VALUE_TYPE:
        definition["value_type"] = parameter.value_type
    return definition


def _canonical_imports(node: ast.ImportFrom) -> ParameterDefinitions:
    """Return the canonical definitions ``from qdash.plugin_sdk.canonical_params import`` binds."""
    if node.level != 0 or node.module != CANONICAL_PARAMS_MODULE:
        return {}
    return {
        alias.asname or alias.name: _definition_of(alias.name)
        for alias in node.names
        if alias.name in CANONICAL_PARAMETERS
    }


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
