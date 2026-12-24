"""Extract ``TaskInfo`` records from task source code without executing it.

Every class in a module, including nested classes, is a task when its body
assigns a non-empty string literal to ``name``. The class attributes read are
``name``, ``task_type``, ``documentation``, ``input_parameters``/``input_spec``,
``run_parameters``/``run_spec``, and ``output_parameters``/``output_spec``, as plain
or annotated assignments; the last assignment of an attribute wins. Parameter
declarations may reference the shared definitions of registry modules the source
imports (see ``registry``).

A class attribute assigned a ``RunParam`` factory call (see ``extract_run_param``) is a
run parameter too, and an attribute assigned ``<RunParams>.bind()`` declares the fields of
that ``TaskRunParams`` class in order (see ``task_run_params``). A class that declares or
inherits either publishes the run parameters ``BaseTask`` merges at run time: inherited
declarations, then its own declarations and ``run_spec`` entries in the order the class
body first assigns them, or, without its own ``run_spec``, the inherited ``run_spec``
followed by every declaration. Inheritance follows Python's C3 method resolution order, so
a more specific class's declaration wins as it does at run time. A base is the class the
same module defines under its simple name, or else the class its name resolves to through
the module's imports (see ``symbols``); an unresolved base is not followed. A class
without any declaration publishes its own ``run_spec`` alone, as before. A ``run_spec``
entry may call a helper function that returns a spec (see ``parameters``).

``documentation`` must be ``None`` or a literal ``TaskDocumentation(...)`` call with
keyword arguments. Any other declaration is reported in
``SourceExtraction.documentation_errors`` and the class docstring is used instead.
A source that cannot be parsed, including one nested too deeply for ``ast.parse``,
yields no tasks.
"""

from __future__ import annotations

import ast
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from qdash.api.lib.task_catalog.parameters import (
    HelperResolver,
    ParameterMetadata,
    extract_parameter_metadata,
    extract_parameter_names,
    extract_run_param,
    extract_run_parameters,
)
from qdash.api.lib.task_catalog.symbols import (
    ClassSymbol,
    ModuleScope,
    NameContext,
    SymbolResolver,
    c3_merge,
)
from qdash.api.lib.task_catalog.task_run_params import TaskRunParamsReader, helper_resolver
from qdash.api.schemas.task_file import TaskInfo
from qdash.plugin_sdk import TaskDocumentation

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from qdash.api.lib.task_catalog.constants import ConstantCollector
    from qdash.api.lib.task_catalog.registry import ParameterNamespaces

logger = logging.getLogger(__name__)

INPUT_PARAMETER_ATTRIBUTES: Final = frozenset({"input_parameters", "input_spec"})
RUN_PARAMETER_ATTRIBUTES: Final = frozenset({"run_parameters", "run_spec"})
OUTPUT_PARAMETER_ATTRIBUTES: Final = frozenset({"output_parameters", "output_spec"})
_LITERAL_ERRORS: Final = (ValueError, TypeError, SyntaxError, MemoryError, RecursionError)
# ``ast.parse`` raises ValueError for null bytes, and RecursionError or MemoryError
# for sources nested too deeply to build an AST for.
PARSE_ERRORS: Final = (SyntaxError, ValueError, RecursionError, MemoryError)


@dataclass
class SourceExtraction:
    """Tasks found in one source file and the documentation declarations rejected."""

    tasks: list[TaskInfo] = field(default_factory=list)
    documentation_errors: list[str] = field(default_factory=list)


_RunParam = tuple[str, dict[str, object]]


@dataclass
class _ClassDeclarations:
    name: str | None = None
    task_type: str | None = None
    documentation: ast.expr | None = None
    input_parameters: ParameterMetadata = field(default_factory=dict)
    run_parameters: ParameterMetadata = field(default_factory=dict)
    run_spec_declared: bool = False
    output_parameters: list[str] = field(default_factory=list)
    # Attributes in the order the class body first assigns them, as in the class namespace.
    attribute_order: dict[str, None] = field(default_factory=dict)
    # Run parameter declarations: a ``RunParam`` attribute or a ``TaskRunParams`` binder,
    # mapped to the serialized keys and metadata it declares, in order.
    run_params: dict[str, list[_RunParam]] = field(default_factory=dict)

    def apply(
        self,
        attribute: str,
        value: ast.expr | None,
        context: _AttributeContext,
    ) -> None:
        self.attribute_order.setdefault(attribute, None)
        self.run_params.pop(attribute, None)
        run_param = extract_run_param(value, context.constants)
        bound = context.bound
        if run_param is not None:
            key, metadata = run_param
            self.run_params[attribute] = [(key or attribute, metadata)]
        elif bound is not None:
            self.run_params[attribute] = bound
        elif attribute == "documentation":
            self.documentation = value
        elif attribute == "name":
            self.name = extract_string_value(value)
        elif attribute == "task_type":
            self.task_type = extract_string_value(value)
        elif attribute in RUN_PARAMETER_ATTRIBUTES:
            self.run_parameters = extract_run_parameters(
                value, context.constants, context.namespaces, context.helpers
            )
            self.run_spec_declared = True
        elif attribute in INPUT_PARAMETER_ATTRIBUTES:
            self.input_parameters = extract_parameter_metadata(
                value, context.constants, context.namespaces
            )
        elif attribute in OUTPUT_PARAMETER_ATTRIBUTES:
            self.output_parameters = extract_parameter_names(value, context.namespaces)


@dataclass(frozen=True)
class _AttributeContext:
    """What one class attribute assignment is read with."""

    constants: Mapping[str, object]
    namespaces: ParameterNamespaces
    helpers: HelperResolver
    # The run parameters the value publishes when it is a ``TaskRunParams`` binder.
    bound: list[_RunParam] | None


def extract_tasks_from_source(
    content: str,
    relative_path: str,
    collector: ConstantCollector,
    origin: Path | None = None,
) -> SourceExtraction:
    """Parse ``content`` and return the task classes it declares.

    Parameters
    ----------
    content : str
        Python source of one task module.
    relative_path : str
        Path published as ``TaskInfo.file_path`` and used in error messages.
    collector : ConstantCollector
        Resolves the module constants parameter defaults may reference, and the modules
        base classes and helpers are imported from.
    origin : Path | None
        File the source was read from; relative imports are unresolved without it.

    """
    result = SourceExtraction()
    try:
        module = ast.parse(content)
    except PARSE_ERRORS as exc:
        logger.warning("Cannot parse task file %s: %s", relative_path, type(exc).__name__)
        return result

    symbols = SymbolResolver(collector)
    scope = symbols.module_scope(module, origin)
    resolver = _RunParameterResolver(symbols, scope)
    nodes = resolver.add_module_classes(module)
    for node in nodes:
        _extract_class(node, resolver.declarations(node), resolver, relative_path, result)
    return result


@dataclass
class _RunParameters:
    """The run parameters one class has at run time, as far as its sources tell."""

    run_spec: ParameterMetadata
    run_params: dict[str, list[_RunParam]]
    # Whether ``run_spec`` is in the class's own namespace at run time: written in its body,
    # or set by ``BaseTask`` when the class has a run parameter declaration.
    defines_run_spec: bool


class _RunParameterResolver:
    """Merge run parameter declarations into ``run_spec`` the way ``BaseTask`` does."""

    def __init__(self, symbols: SymbolResolver, scope: ModuleScope) -> None:
        self._symbols = symbols
        self._scope = scope
        self._reader = TaskRunParamsReader(symbols)
        # The module's classes by simple name; the last one walked wins.
        self._module_classes: dict[str, ast.ClassDef] = {}
        self._classes: dict[ast.ClassDef, ClassSymbol] = {}
        self._declarations: dict[ast.ClassDef, _ClassDeclarations] = {}
        self._mros: dict[ast.ClassDef, list[ast.ClassDef]] = {}
        self._resolved: dict[ast.ClassDef, _RunParameters] = {}

    def add_module_classes(self, module: ast.Module) -> list[ast.ClassDef]:
        """Register every class ``module`` defines, nested ones too, and return them in walk order."""
        enclosing: dict[ast.ClassDef, ast.ClassDef] = {}
        nodes: list[ast.ClassDef] = []
        for node in ast.walk(module):
            if isinstance(node, ast.ClassDef):
                nodes.append(node)
                self._module_classes[node.name] = node
                for statement in node.body:
                    if isinstance(statement, ast.ClassDef):
                        enclosing[statement] = node
        for node in nodes:
            self._symbol(node, enclosing)
        return nodes

    def _symbol(
        self, node: ast.ClassDef, enclosing: Mapping[ast.ClassDef, ast.ClassDef]
    ) -> ClassSymbol:
        symbol = self._classes.get(node)
        if symbol is None:
            parent = enclosing.get(node)
            owner = None if parent is None else self._symbol(parent, enclosing)
            symbol = ClassSymbol(self._scope, node, owner)
            self._classes[node] = symbol
        return symbol

    def declarations(self, node: ast.ClassDef) -> _ClassDeclarations:
        """Return what the body of a registered class declares."""
        declarations = self._declarations.get(node)
        if declarations is None:
            declarations = self._declare(self._classes[node])
            self._declarations[node] = declarations
        return declarations

    def _declare(self, symbol: ClassSymbol) -> _ClassDeclarations:
        scope = symbol.scope
        constants = self._symbols.constants(scope)
        namespaces = self._symbols.namespaces(scope)
        declarations = _ClassDeclarations()
        for attribute, value, statement in _class_attribute_assignments(symbol.node):
            context = NameContext(scope, symbol, statement)
            declarations.apply(
                attribute,
                value,
                _AttributeContext(
                    constants=constants,
                    namespaces=namespaces,
                    helpers=helper_resolver(self._symbols, context),
                    bound=self._reader.binder_fields(value, context),
                ),
            )
        return declarations

    def published(self, node: ast.ClassDef) -> ParameterMetadata:
        """Return the run parameters to publish for the module class ``node``.

        A class without any run parameter declaration publishes its own ``run_spec`` only.
        """
        declarations = self.declarations(node)
        if self._module_classes.get(node.name) is node:
            resolved = self._resolve(node)
        else:
            # Another class of the same name shadows it, so its bases are not followed.
            resolved = _merge([declarations], {})
        return resolved.run_spec if resolved.run_params else declarations.run_parameters

    def _resolve(self, node: ast.ClassDef) -> _RunParameters:
        resolved = self._resolved.get(node)
        if resolved is not None:
            return resolved
        mro = self._mro(node, frozenset())
        # ``cls.run_spec`` resolves to the first base whose namespace holds one.
        inherited: ParameterMetadata = {}
        for base in mro[1:]:
            base_parameters = self._resolve(base)
            if base_parameters.defines_run_spec:
                inherited = base_parameters.run_spec
                break
        resolved = _merge([self.declarations(klass) for klass in mro], inherited)
        self._resolved[node] = resolved
        return resolved

    def _mro(self, node: ast.ClassDef, visiting: frozenset[ast.ClassDef]) -> list[ast.ClassDef]:
        """Return the C3 linearization of ``node`` over the bases that resolve to classes.

        A hierarchy Python could not linearize, or a cycle that shadowed names produce,
        falls back to the class alone.
        """
        cached = self._mros.get(node)
        if cached is not None:
            return cached
        bases = [
            base
            for base in dict.fromkeys(self._bases(node))
            if base not in visiting and base is not node
        ]
        inner = visiting | {node}
        merged = c3_merge([*(self._mro(base, inner) for base in bases), bases])
        mro = [node, *(merged or [])]
        self._mros[node] = mro
        return mro

    def _bases(self, node: ast.ClassDef) -> list[ast.ClassDef]:
        symbol = self._classes[node]
        context = self._symbols.class_context(symbol)
        bases: list[ast.ClassDef] = []
        for base in node.bases:
            if symbol.scope is self._scope and isinstance(base, ast.Name):
                local = self._module_classes.get(base.id)
                if local is not None:
                    bases.append(local)
                    continue
            resolved = self._symbols.resolve(base, context)
            if isinstance(resolved, ClassSymbol):
                self._classes.setdefault(resolved.node, resolved)
                bases.append(resolved.node)
        return bases


def _merge(mro: list[_ClassDeclarations], inherited: ParameterMetadata) -> _RunParameters:
    """Return the run parameters of ``mro[0]`` given its MRO and the ``run_spec`` it inherits."""
    declarations = mro[0]
    effective: dict[str, list[_RunParam]] = {}
    contributed: set[str] = set()
    for klass in reversed(mro):
        for attribute, entries in klass.run_params.items():
            effective[attribute] = entries
            contributed.update(key for key, _ in entries)
    if not effective:
        if declarations.run_spec_declared:
            return _RunParameters(dict(declarations.run_parameters), {}, defines_run_spec=True)
        return _RunParameters(dict(inherited), {}, defines_run_spec=False)
    own = declarations.run_params
    if declarations.run_spec_declared:
        merged: ParameterMetadata = {
            key: dict(metadata)
            for attribute, entries in effective.items()
            if attribute not in own
            for key, metadata in entries
        }
        for attribute in declarations.attribute_order:
            if attribute in RUN_PARAMETER_ATTRIBUTES:
                merged.update(declarations.run_parameters)
            elif attribute in own:
                merged.update((key, dict(metadata)) for key, metadata in own[attribute])
    else:
        merged = {key: dict(value) for key, value in inherited.items() if key not in contributed}
        for entries in effective.values():
            merged.update((key, dict(metadata)) for key, metadata in entries)
    return _RunParameters(merged, effective, defines_run_spec=True)


def _extract_class(
    node: ast.ClassDef,
    declarations: _ClassDeclarations,
    resolver: _RunParameterResolver,
    relative_path: str,
    result: SourceExtraction,
) -> None:
    name = declarations.name
    if name is None or name == "":
        return

    documentation = None
    if declarations.documentation is not None:
        try:
            documentation = extract_documentation(declarations.documentation)
        except ValueError as exc:
            error = f"{relative_path}:{node.name}: {exc}"
            logger.warning("Ignoring task documentation in %s", error)
            if error not in result.documentation_errors:
                result.documentation_errors.append(error)

    result.tasks.append(
        TaskInfo(
            name=name,
            class_name=node.name,
            task_type=declarations.task_type,
            description=documentation.description if documentation else ast.get_docstring(node),
            documentation=documentation,
            file_path=relative_path,
            input_parameters=declarations.input_parameters,
            run_parameters=resolver.published(node),
            output_parameters=declarations.output_parameters,
        )
    )


def _class_attribute_assignments(
    node: ast.ClassDef,
) -> Iterator[tuple[str, ast.expr | None, ast.stmt]]:
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            yield item.target.id, item.value, item
        elif isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    yield target.id, item.value, item


def extract_string_value(node: ast.expr | None) -> str | None:
    """Return the value of a string literal node, or ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def extract_documentation(node: ast.expr) -> TaskDocumentation | None:
    """Read a literal ``TaskDocumentation(...)`` declaration without executing it.

    Raises
    ------
    ValueError
        If the declaration is not a call with literal keyword arguments that
        validate as ``TaskDocumentation``.

    """
    if isinstance(node, ast.Constant) and node.value is None:
        return None
    fields = literal_call_fields(node, "TaskDocumentation")
    try:
        return TaskDocumentation.model_validate(fields)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'documentation'}: {error['msg']}"
            for error in exc.errors()
        )
        raise ValueError(f"invalid TaskDocumentation: {problems}") from None


def literal_call_fields(node: ast.expr, class_name: str) -> dict[str, object]:
    """Return the literal keyword arguments of a ``class_name(...)`` call.

    Nothing is imported or executed.

    Raises
    ------
    ValueError
        If the node is not such a call or an argument is not literal.

    """
    if not isinstance(node, ast.Call) or _call_name(node) != class_name:
        raise ValueError(f"expected a literal {class_name}(...) call")
    if node.args:
        raise ValueError(f"{class_name} fields must be passed as keyword arguments")
    fields: dict[str, object] = {}
    for keyword in node.keywords:
        if keyword.arg is None:
            raise ValueError(f"{class_name} does not accept ** arguments")
        try:
            fields[keyword.arg] = ast.literal_eval(keyword.value)
        except _LITERAL_ERRORS:
            raise ValueError(
                f"{class_name}.{keyword.arg} must be a string literal or a list of string literals"
            ) from None
    return fields


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None
