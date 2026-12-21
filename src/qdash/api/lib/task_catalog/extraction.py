"""Extract ``TaskInfo`` records from task source code without executing it.

Every class in a module, including nested classes, is a task when its body
assigns a non-empty string literal to ``name``. The class attributes read are
``name``, ``task_type``, ``documentation``, ``input_parameters``/``input_spec``,
``run_parameters``/``run_spec``, and ``output_parameters``/``output_spec``, as plain
or annotated assignments; the last assignment of an attribute wins. Parameter
declarations may reference the shared definitions of registry modules the source
imports (see ``registry``).

``documentation`` must be ``None`` or a literal ``TaskDocumentation(...)`` call with
keyword arguments. Any other declaration is reported in
``SourceExtraction.documentation_errors`` and the class docstring is used instead.
A source that cannot be parsed, including one nested too deeply for ``ast.parse``,
yields no tasks.
"""

from __future__ import annotations

import ast
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from qdash.api.lib.task_catalog.parameters import (
    ParameterMetadata,
    extract_parameter_metadata,
    extract_parameter_names,
    extract_run_parameters,
)
from qdash.api.lib.task_catalog.registry import (
    collect_parameter_namespaces,
    iter_parameter_namespaces,
)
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


@dataclass
class _ClassDeclarations:
    name: str | None = None
    task_type: str | None = None
    documentation: ast.expr | None = None
    input_parameters: ParameterMetadata = field(default_factory=dict)
    run_parameters: ParameterMetadata = field(default_factory=dict)
    output_parameters: list[str] = field(default_factory=list)

    def apply(
        self,
        attribute: str,
        value: ast.expr | None,
        constants: Mapping[str, object],
        namespaces: ParameterNamespaces,
    ) -> None:
        if attribute == "documentation":
            self.documentation = value
        elif attribute == "name":
            self.name = extract_string_value(value)
        elif attribute == "task_type":
            self.task_type = extract_string_value(value)
        elif attribute in RUN_PARAMETER_ATTRIBUTES:
            self.run_parameters = extract_run_parameters(value, constants, namespaces)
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
    # A class body runs with its statement, so it sees the bindings of that position; one
    # inside a function body runs only when the function is called, after the module has
    # finished importing, so it sees the module-end bindings.
    module_end = collect_parameter_namespaces(module, origin, collector)
    for statement, namespaces in iter_parameter_namespaces(module, origin, collector):
        for node, scope in _iter_classes(statement, namespaces, module_end):
            _extract_class(node, relative_path, constants, scope, result)
    return result


def _iter_classes(
    statement: ast.stmt,
    namespaces: ParameterNamespaces,
    module_end: ParameterNamespaces,
) -> Iterator[tuple[ast.ClassDef, ParameterNamespaces]]:
    """Yield every class in ``statement``, breadth first, with the namespaces it runs in."""
    pending: deque[tuple[ast.AST, ParameterNamespaces]] = deque([(statement, namespaces)])
    while pending:
        node, scope = pending.popleft()
        if isinstance(node, ast.ClassDef):
            yield node, scope
        deferred = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
        for child in ast.iter_child_nodes(node):
            pending.append((child, module_end if deferred else scope))


def _extract_class(
    node: ast.ClassDef,
    relative_path: str,
    constants: Mapping[str, object],
    namespaces: ParameterNamespaces,
    result: SourceExtraction,
) -> None:
    declarations = _ClassDeclarations()
    for attribute, value in _class_attribute_assignments(node):
        declarations.apply(attribute, value, constants, namespaces)
    if declarations.name is None or declarations.name == "":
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
            name=declarations.name,
            class_name=node.name,
            task_type=declarations.task_type,
            description=documentation.description if documentation else ast.get_docstring(node),
            documentation=documentation,
            file_path=relative_path,
            input_parameters=declarations.input_parameters,
            run_parameters=declarations.run_parameters,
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
