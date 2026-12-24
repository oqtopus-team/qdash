"""Read the run parameters a ``TaskRunParams`` class declares, without importing it.

A task binds a ``TaskRunParams`` subclass with ``run_params = RunParams.bind()``, and
``BaseTask`` merges the class's fields into ``run_spec`` in field order. A class is a
``TaskRunParams`` class when a base is the SDK's ``TaskRunParams``, under any import alias
or re-export (see ``symbols``), or is such a class itself, wherever it is defined. A base
name the module binds nowhere counts when it is ``TaskRunParams``. Its fields are, in
Python's C3 method resolution order over those bases, its annotated assignments of these
forms; a field the class assigns again keeps its first position and takes the last value:

- ``name: <type> = run_param(default, unit=..., description=..., key=...)``. The annotation
  gives ``value_type``: ``int``, ``float``, ``bool``, ``str``, or ``list`` for ``list[int]``
  and ``list[float]``, each optionally ``| None``, ``Optional[...]``, or quoted.
- ``name: tuple[float, ...] = sweep_param("np.linspace", default, ...)``, with
  ``tuple[int, ...]`` or ``| None`` too, publishes the constructor as ``value_type`` when it
  suits the point type (``range`` takes ``int`` points, ``np.logspace`` ``float`` ones).
- ``name: <type> = helper()`` calls a function that takes no arguments and only returns
  one of these forms, such as a backend's shared ``readout_duration_param()``; the call
  it returns is read with the constants of the helper's module, each helper parameter
  reading as its default. A helper with a default that cannot be read is not followed.

``default``, ``unit``, and ``description`` are read like spec keywords (see
``parameters``), a ``list`` or sweep default is published as a tuple as the SDK stores it,
and a string literal ``key=`` replaces the attribute name. A field in any other form, with
an unsupported annotation, or with a keyword the factory does not take is left out.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from qdash.api.lib.task_catalog.expressions import (
    EVALUATION_ERRORS,
    evaluate_expression,
    validate_value,
)
from qdash.api.lib.task_catalog.parameters import (
    MAX_HELPER_DEPTH,
    HelperCall,
    HelperResolver,
    apply_keyword,
)
from qdash.api.lib.task_catalog.symbols import (
    ClassSymbol,
    ExternalSymbol,
    FunctionSymbol,
    NameContext,
    Symbol,
    SymbolResolver,
    c3_merge,
    helper_body,
    tail_name,
)
from qdash.plugin_sdk import Unit

if TYPE_CHECKING:
    from collections.abc import Mapping

TASK_RUN_PARAMS_CLASS: Final = "TaskRunParams"
# The names the SDK's ``TaskRunParams`` is imported under, and the file that defines it.
SDK_TASK_RUN_PARAMS: Final = frozenset(
    {"qdash.plugin_sdk.TaskRunParams", "qdash.plugin_sdk.run_params.TaskRunParams"}
)
_SDK_RUN_PARAMS_FILE: Final = ("qdash", "plugin_sdk", "run_params.py")
BIND_METHOD: Final = "bind"
RUN_PARAM_FACTORY: Final = "run_param"
SWEEP_PARAM_FACTORY: Final = "sweep_param"
_SCALAR_VALUE_TYPES: Final = frozenset({"int", "float", "bool", "str"})
_NUMBER_TYPES: Final = frozenset({"int", "float"})
_SWEEP_VALUE_TYPES: Final[dict[str, frozenset[str]]] = {
    "float": frozenset({"np.linspace", "np.logspace", "np.arange"}),
    "int": frozenset({"np.linspace", "np.arange", "range"}),
}
_FIELD_KEYWORDS: Final = frozenset({"unit", "description", "key"})
_OPTIONAL_WRAPPERS: Final = frozenset({"Optional"})
_LIST_TYPES: Final = frozenset({"list", "List"})
_TUPLE_TYPES: Final = frozenset({"tuple", "Tuple"})
_LITERAL_ERRORS: Final = (ValueError, TypeError, SyntaxError, MemoryError, RecursionError)

RunParamEntry = tuple[str, dict[str, object]]
"""A run parameter's serialized key and its published metadata."""


@dataclass(frozen=True)
class _FieldType:
    """What a field annotation declares: a ``run_param`` value type or sweep point type."""

    value_type: str | None = None
    sweep_points: str | None = None


def annotation_type(node: ast.expr) -> _FieldType | None:
    """Return what a field annotation declares, or ``None`` when the SDK refuses it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except _LITERAL_ERRORS:
            return None
    node = _strip_optional(node)
    name = tail_name(node)
    if name in _SCALAR_VALUE_TYPES:
        return _FieldType(value_type=name)
    if not isinstance(node, ast.Subscript):
        return None
    container = tail_name(node.value)
    arguments = node.slice
    if container in _LIST_TYPES and tail_name(arguments) in _NUMBER_TYPES:
        return _FieldType(value_type="list")
    if (
        container in _TUPLE_TYPES
        and isinstance(arguments, ast.Tuple)
        and len(arguments.elts) == 2
        and isinstance(arguments.elts[1], ast.Constant)
        and arguments.elts[1].value is Ellipsis
        and tail_name(arguments.elts[0]) in _NUMBER_TYPES
    ):
        return _FieldType(sweep_points=tail_name(arguments.elts[0]))
    return None


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _strip_optional(node: ast.expr) -> ast.expr:
    """Return ``T`` for ``T | None``, ``None | T``, ``Optional[T]``, or ``Union[T, None]``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        if _is_none(node.right):
            return node.left
        if _is_none(node.left):
            return node.right
        return node
    if not isinstance(node, ast.Subscript):
        return node
    wrapper = tail_name(node.value)
    if wrapper in _OPTIONAL_WRAPPERS:
        return node.slice
    if wrapper == "Union" and isinstance(node.slice, ast.Tuple) and len(node.slice.elts) == 2:
        first, second = node.slice.elts
        if _is_none(second):
            return first
        if _is_none(first):
            return second
    return node


def is_sdk_task_run_params(symbol: Symbol | None) -> bool:
    """Return whether ``symbol`` is the SDK's ``TaskRunParams``, however it was imported."""
    if isinstance(symbol, ExternalSymbol):
        return symbol.qualname in SDK_TASK_RUN_PARAMS
    if not isinstance(symbol, ClassSymbol) or symbol.enclosing is not None:
        return False
    origin = symbol.scope.origin
    return (
        symbol.node.name == TASK_RUN_PARAMS_CLASS
        and origin is not None
        and origin.parts[-len(_SDK_RUN_PARAMS_FILE) :] == _SDK_RUN_PARAMS_FILE
    )


def helper_resolver(
    symbols: SymbolResolver,
    context: NameContext,
    shadowed: frozenset[str] = frozenset(),
) -> HelperResolver:
    """Return the resolver of helper calls made where ``context`` says.

    A call to a name in ``shadowed``, a parameter of the helper making the call, is not
    followed: it does not name the module-level function.
    """

    def resolve(call: ast.Call) -> HelperCall | None:
        if isinstance(call.func, ast.Name) and call.func.id in shadowed:
            return None
        symbol = symbols.resolve(call.func, context)
        if not isinstance(symbol, FunctionSymbol):
            return None
        body = helper_body(symbol)
        if body is None:
            return None
        constants = symbols.constants(symbol.scope)
        parameters = _parameter_values(body.defaults, constants)
        if parameters is None:
            return None
        return HelperCall(
            body.expression,
            {**constants, **parameters},
            helper_resolver(symbols, NameContext(symbol.scope), frozenset(parameters)),
        )

    return resolve


def _parameter_values(
    defaults: Mapping[str, ast.expr], constants: Mapping[str, object]
) -> dict[str, object] | None:
    """Return each helper parameter's default value, or ``None`` when one cannot be read.

    A default is evaluated where the function is defined, with the module constants. A
    helper whose default cannot be read is not followed: its parameter would otherwise
    read as the module variable of the same name.
    """
    values: dict[str, object] = {}
    for name, node in defaults.items():
        try:
            value = ast.literal_eval(node)
        except _LITERAL_ERRORS:
            try:
                value = evaluate_expression(node, constants)
            except EVALUATION_ERRORS:
                return None
        try:
            values[name] = validate_value(value)
        except ValueError:
            return None
    return values


@dataclass
class TaskRunParamsReader:
    """Read ``TaskRunParams`` classes and the binders that publish them."""

    symbols: SymbolResolver
    _bases: dict[ast.ClassDef, list[ClassSymbol] | None] = field(default_factory=dict)
    _mros: dict[ast.ClassDef, list[ClassSymbol]] = field(default_factory=dict)

    def binder_fields(
        self, value: ast.expr | None, context: NameContext
    ) -> list[RunParamEntry] | None:
        """Return the run parameters a ``<RunParams>.bind()`` call publishes, in order.

        ``None`` means ``value`` is not such a call to a ``TaskRunParams`` class found.
        """
        if (
            not isinstance(value, ast.Call)
            or value.args
            or value.keywords
            or not isinstance(value.func, ast.Attribute)
            or value.func.attr != BIND_METHOD
        ):
            return None
        target = self.symbols.resolve(value.func.value, context)
        if not isinstance(target, ClassSymbol):
            return None
        fields = self.fields(target)
        return None if fields is None else list(fields.values())

    def fields(self, symbol: ClassSymbol) -> dict[str, RunParamEntry] | None:
        """Return the fields of a ``TaskRunParams`` class by attribute, or ``None`` for another class."""
        if self._params_bases(symbol, frozenset()) is None:
            return None
        merged: dict[str, RunParamEntry] = {}
        for klass in reversed(self._mro(symbol, frozenset())):
            merged.update(self._own_fields(klass))
        return merged

    def _params_bases(
        self, symbol: ClassSymbol, visiting: frozenset[ast.ClassDef]
    ) -> list[ClassSymbol] | None:
        """Return the ``TaskRunParams`` bases of ``symbol``, or ``None`` when it is not one."""
        if symbol.node in self._bases:
            return self._bases[symbol.node]
        if symbol.node in visiting:
            return None
        inner = visiting | {symbol.node}
        context = self.symbols.class_context(symbol)
        bases: list[ClassSymbol] = []
        derives_root = False
        for base in symbol.node.bases:
            resolved = self.symbols.resolve(base, context)
            # A base name bound nowhere in the module, as when a relative import cannot be
            # located, is taken at its word.
            if is_sdk_task_run_params(resolved) or (
                resolved is None and tail_name(base) == TASK_RUN_PARAMS_CLASS
            ):
                derives_root = True
            elif (
                isinstance(resolved, ClassSymbol)
                and self._params_bases(resolved, inner) is not None
            ):
                bases.append(resolved)
        result = bases if bases or derives_root else None
        self._bases[symbol.node] = result
        return result

    def _mro(self, symbol: ClassSymbol, visiting: frozenset[ast.ClassDef]) -> list[ClassSymbol]:
        """Return the C3 linearization of ``symbol`` over its ``TaskRunParams`` bases.

        A hierarchy Python could not linearize falls back to the class alone.
        """
        cached = self._mros.get(symbol.node)
        if cached is not None:
            return cached
        inner = visiting | {symbol.node}
        bases = [
            base for base in self._params_bases(symbol, frozenset()) or [] if base.node not in inner
        ]
        by_node = {base.node: base for base in bases}
        linearizations: list[list[ast.ClassDef]] = []
        for base in bases:
            mro = self._mro(base, inner)
            by_node.update((klass.node, klass) for klass in mro)
            linearizations.append([klass.node for klass in mro])
        merged = c3_merge([*linearizations, [base.node for base in bases]])
        result = [symbol, *(by_node[node] for node in merged or [])]
        self._mros[symbol.node] = result
        return result

    def _own_fields(self, symbol: ClassSymbol) -> dict[str, RunParamEntry]:
        fields: dict[str, RunParamEntry] = {}
        for statement in symbol.node.body:
            if (
                not isinstance(statement, ast.AnnAssign)
                or not isinstance(statement.target, ast.Name)
                or statement.value is None
            ):
                continue
            attribute = statement.target.id
            context = NameContext(symbol.scope, symbol, statement)
            read = self._field(
                statement.annotation,
                statement.value,
                self.symbols.constants(symbol.scope),
                helper_resolver(self.symbols, context),
                0,
            )
            if read is None:
                fields.pop(attribute, None)
            else:
                key, metadata = read
                fields[attribute] = (key or attribute, metadata)
        return fields

    def _field(
        self,
        annotation: ast.expr,
        value: ast.expr,
        constants: Mapping[str, object],
        helpers: HelperResolver,
        depth: int,
    ) -> tuple[str | None, dict[str, object]] | None:
        declared = annotation_type(annotation)
        if declared is None or not isinstance(value, ast.Call):
            return None
        factory = tail_name(value.func)
        if factory == RUN_PARAM_FACTORY:
            return _run_param(value, declared, constants)
        if factory == SWEEP_PARAM_FACTORY:
            return _sweep_param(value, declared, constants)
        if value.args or value.keywords or depth >= MAX_HELPER_DEPTH:
            return None
        helper = helpers(value)
        if helper is None:
            return None
        return self._field(
            annotation, helper.expression, helper.constants, helper.helpers, depth + 1
        )


def _run_param(
    call: ast.Call, declared: _FieldType, constants: Mapping[str, object]
) -> tuple[str | None, dict[str, object]] | None:
    if declared.value_type is None or len(call.args) > 1:
        return None
    default = call.args[0] if call.args else None
    keywords: list[ast.keyword] = []
    for keyword in call.keywords:
        if keyword.arg == "default" and default is None:
            default = keyword.value
        else:
            keywords.append(keyword)
    if default is None:
        return None
    return _entry(declared.value_type, default, keywords, constants)


def _sweep_param(
    call: ast.Call, declared: _FieldType, constants: Mapping[str, object]
) -> tuple[str | None, dict[str, object]] | None:
    points = declared.sweep_points
    if points is None or len(call.args) != 2:
        return None
    value_type, default = call.args
    if not isinstance(value_type, ast.Constant) or not isinstance(value_type.value, str):
        return None
    if value_type.value not in _SWEEP_VALUE_TYPES[points]:
        return None
    return _entry(value_type.value, default, call.keywords, constants)


def _entry(
    value_type: str,
    default: ast.expr,
    keywords: list[ast.keyword],
    constants: Mapping[str, object],
) -> tuple[str | None, dict[str, object]] | None:
    """Return the key and metadata of a field, or ``None`` when a keyword is unreadable."""
    metadata: dict[str, object] = {
        "unit": Unit.none.value,
        "description": "",
        "value_type": value_type,
    }
    key: str | None = None
    for keyword in keywords:
        if keyword.arg not in _FIELD_KEYWORDS:
            return None
        if keyword.arg == "key":
            if not isinstance(keyword.value, ast.Constant) or not isinstance(
                keyword.value.value, str
            ):
                return None
            key = keyword.value.value
        else:
            apply_keyword(metadata, keyword, constants)
    apply_keyword(metadata, ast.keyword(arg="default", value=default), constants)
    if "default_value" in metadata:
        value = metadata.pop("default_value")
        # The SDK stores a list or sweep default as a tuple.
        metadata["value"] = tuple(value) if isinstance(value, list) else value
    return key, metadata
