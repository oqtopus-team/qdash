"""Extract ``TaskInfo`` records from task source code without executing it.

Every class in a module, including nested classes, is a task when its body
assigns a non-empty string literal to ``name``. The class attributes read are
``name``, ``task_type``, ``documentation``, ``input_parameters``/``input_spec``,
``run_parameters``/``run_spec``, and ``output_parameters``/``output_spec``, as plain
or annotated assignments; the last assignment of an attribute wins. Parameter
declarations may reference the shared definitions of registry modules the source
imports (see ``registry``).

A class attribute assigned a ``RunParam`` factory call (see ``extract_run_param``) is a
run parameter too. A class that declares or inherits one publishes the run parameters
``BaseTask`` merges at run time: inherited ``RunParam`` attributes, then its own
attributes and ``run_spec`` entries in the order the class body first assigns them, or,
without its own ``run_spec``, the inherited ``run_spec`` followed by every ``RunParam``.
Inheritance follows Python's C3 method resolution order over the base classes the same
module defines, by their simple name, so a more specific class's ``RunParam`` wins as it
does at run time; other bases are not followed. A class without any ``RunParam`` publishes
its own ``run_spec`` alone, as before.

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
    ParameterMetadata,
    extract_parameter_metadata,
    extract_parameter_names,
    extract_run_param,
    extract_run_parameters,
)
from qdash.api.lib.task_catalog.registry import collect_parameter_namespaces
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
    # ``RunParam`` attributes: the attribute mapped to its serialized key and metadata.
    run_params: dict[str, _RunParam] = field(default_factory=dict)
    bases: list[str] = field(default_factory=list)

    def apply(
        self,
        attribute: str,
        value: ast.expr | None,
        constants: Mapping[str, object],
        namespaces: ParameterNamespaces,
    ) -> None:
        self.attribute_order.setdefault(attribute, None)
        self.run_params.pop(attribute, None)
        run_param = extract_run_param(value, constants)
        if run_param is not None:
            key, metadata = run_param
            self.run_params[attribute] = (key or attribute, metadata)
        elif attribute == "documentation":
            self.documentation = value
        elif attribute == "name":
            self.name = extract_string_value(value)
        elif attribute == "task_type":
            self.task_type = extract_string_value(value)
        elif attribute in RUN_PARAMETER_ATTRIBUTES:
            self.run_parameters = extract_run_parameters(value, constants, namespaces)
            self.run_spec_declared = True
        elif attribute in INPUT_PARAMETER_ATTRIBUTES:
            self.input_parameters = extract_parameter_metadata(value, constants, namespaces)
        elif attribute in OUTPUT_PARAMETER_ATTRIBUTES:
            self.output_parameters = extract_parameter_names(value, namespaces)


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
        Resolves the module constants parameter defaults may reference.
    origin : Path | None
        File the source was read from; relative imports are unresolved without it.

    """
    result = SourceExtraction()
    try:
        module = ast.parse(content)
    except PARSE_ERRORS as exc:
        logger.warning("Cannot parse task file %s: %s", relative_path, type(exc).__name__)
        return result

    constants = collector.collect(module, origin)
    namespaces = collect_parameter_namespaces(module, origin, collector)
    classes: list[tuple[ast.ClassDef, _ClassDeclarations]] = []
    for node in ast.walk(module):
        if isinstance(node, ast.ClassDef):
            declarations = _ClassDeclarations(
                bases=[base.id for base in node.bases if isinstance(base, ast.Name)]
            )
            for attribute, value in _class_attribute_assignments(node):
                declarations.apply(attribute, value, constants, namespaces)
            classes.append((node, declarations))
    resolver = _RunParameterResolver({node.name: decl for node, decl in classes})
    for node, declarations in classes:
        _extract_class(node, declarations, resolver, relative_path, result)
    return result


@dataclass
class _RunParameters:
    """The run parameters one class has at run time, as far as its module tells."""

    run_spec: ParameterMetadata
    run_params: dict[str, _RunParam]
    # Whether ``run_spec`` is in the class's own namespace at run time: written in its body,
    # or set by ``BaseTask`` when the class has a ``RunParam``.
    defines_run_spec: bool


class _RunParameterResolver:
    """Merge ``RunParam`` attributes into ``run_spec`` the way ``BaseTask`` does."""

    def __init__(self, classes: Mapping[str, _ClassDeclarations]) -> None:
        self._classes = classes
        self._mros: dict[str, list[str]] = {}
        self._resolved: dict[str, _RunParameters] = {}

    def published(self, class_name: str, declarations: _ClassDeclarations) -> ParameterMetadata:
        """Return the run parameters to publish for the class ``declarations`` describes.

        A class without any ``RunParam`` publishes its own ``run_spec`` only.
        """
        if self._classes.get(class_name) is declarations:
            resolved = self._resolve(class_name)
        else:
            # Another class of the same name shadows it, so its bases are not followed.
            resolved = _merge([declarations], {})
        return resolved.run_spec if resolved.run_params else declarations.run_parameters

    def _resolve(self, class_name: str) -> _RunParameters:
        resolved = self._resolved.get(class_name)
        if resolved is not None:
            return resolved
        mro = self._mro(class_name, frozenset())
        # ``cls.run_spec`` resolves to the first base whose namespace holds one.
        inherited: ParameterMetadata = {}
        for base in mro[1:]:
            base_parameters = self._resolve(base)
            if base_parameters.defines_run_spec:
                inherited = base_parameters.run_spec
                break
        resolved = _merge([self._classes[name] for name in mro], inherited)
        self._resolved[class_name] = resolved
        return resolved

    def _mro(self, class_name: str, visiting: frozenset[str]) -> list[str]:
        """Return the C3 linearization of ``class_name`` over this module's classes.

        A base defined elsewhere is left out. A hierarchy Python could not linearize, or a
        cycle that shadowed names produce, falls back to the class alone.
        """
        cached = self._mros.get(class_name)
        if cached is not None:
            return cached
        bases = [
            base
            for base in dict.fromkeys(self._classes[class_name].bases)
            if base in self._classes and base not in visiting and base != class_name
        ]
        inner = visiting | {class_name}
        merged = _c3_merge([*(self._mro(base, inner) for base in bases), bases])
        mro = [class_name, *(merged or [])]
        self._mros[class_name] = mro
        return mro


def _c3_merge(sequences: list[list[str]]) -> list[str] | None:
    """Merge base linearizations as Python's C3 does, or return ``None`` when it cannot."""
    pending = [list(sequence) for sequence in sequences if sequence]
    merged: list[str] = []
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


def _merge(mro: list[_ClassDeclarations], inherited: ParameterMetadata) -> _RunParameters:
    """Return the run parameters of ``mro[0]`` given its MRO and the ``run_spec`` it inherits."""
    declarations = mro[0]
    effective: dict[str, _RunParam] = {}
    contributed: set[str] = set()
    for klass in reversed(mro):
        for attribute, (key, metadata) in klass.run_params.items():
            effective[attribute] = (key, metadata)
            contributed.add(key)
    if not effective:
        if declarations.run_spec_declared:
            return _RunParameters(dict(declarations.run_parameters), {}, defines_run_spec=True)
        return _RunParameters(dict(inherited), {}, defines_run_spec=False)
    own = declarations.run_params
    if declarations.run_spec_declared:
        merged: ParameterMetadata = {
            key: dict(metadata)
            for attribute, (key, metadata) in effective.items()
            if attribute not in own
        }
        for attribute in declarations.attribute_order:
            if attribute in RUN_PARAMETER_ATTRIBUTES:
                merged.update(declarations.run_parameters)
            elif attribute in own:
                key, metadata = own[attribute]
                merged[key] = dict(metadata)
    else:
        merged = {key: dict(value) for key, value in inherited.items() if key not in contributed}
        for key, metadata in effective.values():
            merged[key] = dict(metadata)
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
            run_parameters=resolver.published(node.name, declarations),
            output_parameters=declarations.output_parameters,
        )
    )


def _class_attribute_assignments(node: ast.ClassDef) -> Iterator[tuple[str, ast.expr | None]]:
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            yield item.target.id, item.value
        elif isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    yield target.id, item.value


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
