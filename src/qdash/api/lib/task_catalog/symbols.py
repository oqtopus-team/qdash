"""Resolve the classes and functions a task module names, without importing anything.

A task class may inherit from a class another module defines, and a run parameter may be
declared by a helper function another module defines, such as
``readout_duration_run_parameter()``. ``SymbolResolver`` follows the names a module binds
to the definitions they name:

- A module-level ``class`` or ``def`` statement binds its name. When a module binds a
  name more than once, the last binding in the module body wins, as once the module ran.
- ``from <module> import <name> [as <alias>]`` binds what ``<name>`` names in
  ``<module>``, so re-exports are followed, or else the submodule ``<module>.<name>``.
  ``import <module> [as <alias>]`` binds the module.
- ``<a>.<b>`` names what ``<b>`` names in module ``<a>``, or the class or function class
  ``<a>`` defines or inherits as ``<b>``, following its C3 method resolution order.
- An absolute import from a module the import roots do not hold names an
  ``ExternalSymbol`` by its qualified name, such as ``qdash.plugin_sdk.TaskRunParams`` for
  ``from qdash.plugin_sdk import TaskRunParams as Params``, so it can still be recognized.
- A name used in a class body is looked up in the statements of that body before the one
  using it, then in the module, as Python does. A base class of a nested class is looked
  up in the body of the class that encloses it.

Modules are located and parsed through ``ConstantCollector``, so the same import roots and
confinement apply and nothing is imported or executed. Only module-level imports are
followed, not those under ``if TYPE_CHECKING:`` or inside functions, and a chain of more
than ``MAX_IMPORT_DEPTH`` imports, which an import cycle also makes, resolves to nothing.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

from qdash.api.lib.task_catalog.constants import MAX_IMPORT_DEPTH
from qdash.api.lib.task_catalog.registry import collect_parameter_namespaces

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from qdash.api.lib.task_catalog.constants import ConstantCollector
    from qdash.api.lib.task_catalog.registry import ParameterNamespaces

_T = TypeVar("_T")


@dataclass(eq=False)
class ModuleScope:
    """A parsed module and the file it was read from, ``None`` when unknown."""

    module: ast.Module
    origin: Path | None


@dataclass(frozen=True, eq=False)
class ClassSymbol:
    """A class definition, with the class whose body defines it when it is nested."""

    scope: ModuleScope
    node: ast.ClassDef
    enclosing: ClassSymbol | None = None


@dataclass(frozen=True, eq=False)
class FunctionSymbol:
    """A function definition at module level or in a class body."""

    scope: ModuleScope
    node: ast.FunctionDef


@dataclass(frozen=True)
class ExternalSymbol:
    """What an absolute import names in a module that cannot be read, by qualified name."""

    qualname: str


Symbol = ModuleScope | ClassSymbol | FunctionSymbol | ExternalSymbol


@dataclass(frozen=True)
class HelperBody:
    """What a helper returns, and the default each of its parameters takes."""

    expression: ast.expr
    defaults: dict[str, ast.expr]


@dataclass(frozen=True)
class NameContext:
    """Where a name is used: its module and, in a class body, the class and statement."""

    scope: ModuleScope
    owner: ClassSymbol | None = None
    statement: ast.stmt | None = None


@dataclass
class SymbolResolver:
    """Follow names to their definitions across the modules ``collector`` can read."""

    collector: ConstantCollector
    _scopes: dict[Path, ModuleScope] = field(default_factory=dict, repr=False)
    _constants: dict[ModuleScope, dict[str, object]] = field(default_factory=dict, repr=False)
    _namespaces: dict[ModuleScope, ParameterNamespaces] = field(default_factory=dict, repr=False)
    _mros: dict[ast.ClassDef, list[ClassSymbol]] = field(default_factory=dict, repr=False)
    _linearizing: set[ast.ClassDef] = field(default_factory=set, repr=False)

    def module_scope(self, module: ast.Module, origin: Path | None) -> ModuleScope:
        """Return the scope of ``module``, read from ``origin``, shared per file."""
        if origin is None:
            return ModuleScope(module, None)
        resolved = origin.resolve()
        scope = self._scopes.get(resolved)
        if scope is None or scope.module is not module:
            scope = ModuleScope(module, resolved)
            self._scopes[resolved] = scope
        return scope

    def constants(self, scope: ModuleScope) -> dict[str, object]:
        """Return the constants ``scope``'s module defines or imports (see ``constants``)."""
        cached = self._constants.get(scope)
        if cached is None:
            cached = self.collector.collect(scope.module, scope.origin)
            self._constants[scope] = cached
        return cached

    def namespaces(self, scope: ModuleScope) -> ParameterNamespaces:
        """Return the parameter registries ``scope``'s module imports (see ``registry``)."""
        cached = self._namespaces.get(scope)
        if cached is None:
            cached = collect_parameter_namespaces(scope.module, scope.origin, self.collector)
            self._namespaces[scope] = cached
        return cached

    def resolve(self, node: ast.expr, context: NameContext) -> Symbol | None:
        """Return the definition a ``<name>`` or ``<a>.<b>`` expression names, if any."""
        if isinstance(node, ast.Name):
            local = self._local(node.id, context)
            return local if local is not None else self.lookup(context.scope, node.id)
        if isinstance(node, ast.Attribute):
            owner = self.resolve(node.value, context)
            if isinstance(owner, ModuleScope):
                return self.lookup(owner, node.attr)
            if isinstance(owner, ClassSymbol):
                return self.class_attribute(owner, node.attr)
            if isinstance(owner, ExternalSymbol):
                return ExternalSymbol(f"{owner.qualname}.{node.attr}")
        return None

    def class_attribute(self, owner: ClassSymbol, name: str) -> Symbol | None:
        """Return the class or function ``owner`` defines or inherits as ``name``."""
        for klass in self.class_mro(owner):
            member = _member(klass, name, None)
            if member is not None:
                return member
        return None

    def class_mro(self, symbol: ClassSymbol) -> list[ClassSymbol]:
        """Return the C3 linearization of ``symbol`` over the bases that resolve to classes.

        A hierarchy Python could not linearize falls back to the class alone, and a cycle,
        which shadowed names can produce, is cut where it closes.
        """
        cached = self._mros.get(symbol.node)
        if cached is not None:
            return cached
        if symbol.node in self._linearizing:
            return [symbol]
        self._linearizing.add(symbol.node)
        try:
            bases: list[ClassSymbol] = []
            for base in symbol.node.bases:
                resolved = self.resolve(base, self.class_context(symbol))
                if isinstance(resolved, ClassSymbol) and resolved.node is not symbol.node:
                    bases.append(resolved)
            by_node = {base.node: base for base in bases}
            linearizations: list[list[ast.ClassDef]] = []
            for base in bases:
                mro = self.class_mro(base)
                by_node.update((klass.node, klass) for klass in mro)
                linearizations.append([klass.node for klass in mro])
            merged = c3_merge([*linearizations, [base.node for base in bases]])
        finally:
            self._linearizing.discard(symbol.node)
        result = [symbol, *(by_node[node] for node in merged or [])]
        self._mros[symbol.node] = result
        return result

    def lookup(self, scope: ModuleScope, name: str, depth: int = 0) -> Symbol | None:
        """Return what module-level ``name`` names in ``scope`` once the module has run."""
        binding: ast.stmt | None = None
        bound_alias: ast.alias | None = None
        for statement in scope.module.body:
            if isinstance(statement, (ast.ClassDef, ast.FunctionDef)) and statement.name == name:
                binding, bound_alias = statement, None
            elif isinstance(statement, (ast.ImportFrom, ast.Import)):
                for alias in statement.names:
                    if _bound_name(statement, alias) == name:
                        binding, bound_alias = statement, alias
        if isinstance(binding, ast.ClassDef):
            return ClassSymbol(scope, binding)
        if isinstance(binding, ast.FunctionDef):
            return FunctionSymbol(scope, binding)
        if bound_alias is None or depth >= MAX_IMPORT_DEPTH:
            return None
        if isinstance(binding, ast.ImportFrom):
            return self._imported(scope, binding, bound_alias, depth + 1)
        if isinstance(binding, ast.Import):
            module = (
                bound_alias.name
                if bound_alias.asname is not None
                else bound_alias.name.split(".")[0]
            )
            found = self._module(scope, module, 0)
            return found if found is not None else ExternalSymbol(module)
        return None

    def class_context(self, symbol: ClassSymbol) -> NameContext:
        """Return where the base classes of ``symbol`` are looked up."""
        enclosing = symbol.enclosing
        if enclosing is None:
            return NameContext(symbol.scope)
        return NameContext(symbol.scope, enclosing, symbol.node)

    def _local(self, name: str, context: NameContext) -> Symbol | None:
        owner = context.owner
        if owner is None:
            return None
        return _member(owner, name, context.statement)

    def _imported(
        self, scope: ModuleScope, node: ast.ImportFrom, alias: ast.alias, depth: int
    ) -> Symbol | None:
        source: ModuleScope | None = None
        if node.module is not None:
            source = self._module(scope, node.module, node.level)
            if source is not None:
                symbol = self.lookup(source, alias.name, depth)
                if symbol is not None:
                    return symbol
        submodule = alias.name if node.module is None else f"{node.module}.{alias.name}"
        found = self._module(scope, submodule, node.level)
        if found is None and node.level == 0 and node.module is not None and source is None:
            return ExternalSymbol(submodule)
        return found

    def _module(self, scope: ModuleScope, module: str, level: int) -> ModuleScope | None:
        path = self.collector.resolve_import(
            ast.ImportFrom(module=module, names=[], level=level), scope.origin
        )
        if path is None:
            return None
        parsed = self.collector.parse_module(path)
        return None if parsed is None else self.module_scope(parsed, path)


def helper_body(function: FunctionSymbol) -> HelperBody | None:
    """Return what a helper returns, if its body is one ``return`` callable without arguments.

    A leading docstring is allowed. A function with a parameter that has no default, a
    ``*args`` or ``**kwargs`` parameter, or a decorator returns ``None``: calling it without
    arguments would not be a plain call. The returned expression sees each parameter as
    its default, not as the module variable of the same name.
    """
    node = function.node
    arguments = node.args
    positional = [*arguments.posonlyargs, *arguments.args]
    if (
        node.decorator_list
        or arguments.vararg is not None
        or arguments.kwarg is not None
        or len(arguments.defaults) != len(positional)
    ):
        return None
    defaults = {
        argument.arg: default
        for argument, default in zip(positional, arguments.defaults, strict=True)
    }
    for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True):
        if default is None:
            return None
        defaults[argument.arg] = default
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
        return None
    return HelperBody(body[0].value, defaults)


def _bound_name(statement: ast.ImportFrom | ast.Import, alias: ast.alias) -> str:
    if alias.asname is not None:
        return alias.asname
    return alias.name if isinstance(statement, ast.ImportFrom) else alias.name.split(".")[0]


def _member(owner: ClassSymbol, name: str, before: ast.stmt | None) -> Symbol | None:
    """Return the class or function ``owner``'s body defines as ``name`` before ``before``."""
    found: Symbol | None = None
    statements: Sequence[ast.stmt] = owner.node.body
    for statement in statements:
        if statement is before:
            break
        if isinstance(statement, ast.ClassDef) and statement.name == name:
            found = ClassSymbol(owner.scope, statement, owner)
        elif isinstance(statement, ast.FunctionDef) and statement.name == name:
            found = FunctionSymbol(owner.scope, statement)
    return found


def c3_merge(sequences: list[list[_T]]) -> list[_T] | None:
    """Merge base linearizations as Python's C3 does, or return ``None`` when it cannot."""
    pending = [list(sequence) for sequence in sequences if sequence]
    merged: list[_T] = []
    while pending:
        head = next(
            (
                sequence[0]
                for sequence in pending
                if not any(sequence[0] in other[1:] for other in pending)
            ),
            None,
        )
        if head is None:
            return None
        merged.append(head)
        pending = [
            rest
            for rest in (sequence[1:] if sequence[0] == head else sequence for sequence in pending)
            if rest
        ]
    return merged


def tail_name(node: ast.expr) -> str | None:
    """Return the last name of a ``<name>`` or ``<a>.<b>`` expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None
