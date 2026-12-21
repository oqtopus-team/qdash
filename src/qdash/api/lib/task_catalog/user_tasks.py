"""Check the source of a project-defined task and read its catalog entry without running it.

A project member registers a task as the source of one Python module. The API never imports
it: the source is parsed with ``ast`` and its task read by ``extract_tasks_from_source``, the
same rules the built-in catalog follows, so the catalog shows exactly what a worker will
register. A source is accepted when:

- it parses as Python;
- it declares exactly one task, a module-level class whose body assigns a non-empty string
  literal to ``name``, that names at least one base class (``BaseTask`` or a backend's task
  base class, such as ``QubexTask``);
- the task name is an identifier of at most ``MAX_USER_TASK_NAME_LENGTH`` characters and, when
  the caller names the task, equals that name;
- a ``backend`` the class body assigns as a literal names the registration's backend;
- its ``documentation``, when declared, is a literal ``TaskDocumentation(...)`` call.

Whether the base class really derives from ``BaseTask`` and whether its imports resolve can only
be known by importing it, so the worker checks both when it loads the task.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from typing_extensions import override

from qdash.api.lib.task_catalog.constants import ConstantCollector, default_import_roots
from qdash.api.lib.task_catalog.extraction import (
    PARSE_ERRORS,
    extract_string_value,
    extract_tasks_from_source,
)

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

MAX_USER_TASK_NAME_LENGTH: Final = 100
USER_TASK_NAME_PATTERN: Final = re.compile(
    rf"[A-Za-z][A-Za-z0-9_]{{0,{MAX_USER_TASK_NAME_LENGTH - 1}}}"
)


@dataclass(frozen=True)
class SourceProblem:
    """One reason a task source was rejected, at a 1-based line and column when known."""

    message: str
    line: int | None = None
    column: int | None = None

    @override
    def __str__(self) -> str:
        return self.message if self.line is None else f"line {self.line}: {self.message}"


@dataclass
class UserTaskAnalysis:
    """The outcome of checking one task source: its task, or the problems found."""

    task: TaskInfo | None = None
    problems: list[SourceProblem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.task is not None and not self.problems


def user_task_file_path(backend: str, task_name: str) -> str:
    """The display path of a project task in catalogs; it names no file on disk."""
    return f"user-tasks/{backend}/{task_name}.py"


def is_valid_user_task_name(name: str) -> bool:
    """Whether ``name`` may name a project task."""
    return USER_TASK_NAME_PATTERN.fullmatch(name) is not None


def analyze_user_task_source(
    source: str,
    *,
    backend: str,
    task_name: str | None = None,
    collector: ConstantCollector | None = None,
) -> UserTaskAnalysis:
    """Check ``source`` and read the task it declares, without importing or running it.

    Parameters
    ----------
    source : str
        Python source of the task module.
    backend : str
        Backend the task is registered for.
    task_name : str | None
        The name the caller registers the task under; ``None`` accepts the one task the
        source declares.
    collector : ConstantCollector | None
        Resolves module constants and the parameter registries the source imports. Defaults
        to one rooted at ``sys.path``, so imports of installed task packages resolve
        statically.

    """
    analysis = UserTaskAnalysis()
    try:
        module = ast.parse(source)
    except SyntaxError as exc:
        analysis.problems.append(
            SourceProblem(f"Invalid Python syntax: {exc.msg}", exc.lineno, exc.offset)
        )
        return analysis
    except PARSE_ERRORS as exc:
        analysis.problems.append(SourceProblem(f"Cannot parse the source: {type(exc).__name__}"))
        return analysis

    path = user_task_file_path(backend, task_name or "task")
    collector = collector or ConstantCollector(import_roots=default_import_roots())
    extraction = extract_tasks_from_source(source, path, collector)
    analysis.problems.extend(
        SourceProblem(error.removeprefix(f"{path}:")) for error in extraction.documentation_errors
    )

    tasks = extraction.tasks
    if not tasks:
        expected = task_name or "<TaskName>"
        analysis.problems.append(
            SourceProblem(
                "The source declares no task: define a module-level class that subclasses "
                f'BaseTask (or a backend task base class) and sets name = "{expected}"'
            )
        )
        return analysis
    if len(tasks) > 1:
        names = ", ".join(task.name for task in tasks)
        analysis.problems.append(
            SourceProblem(f"The source declares {len(tasks)} tasks ({names}); register one task")
        )
        return analysis

    task = tasks[0]
    node = _module_class(module, task.class_name)
    if node is None:
        analysis.problems.append(
            SourceProblem(f"Task class {task.class_name} must be defined at module level")
        )
        return analysis
    if task_name is not None and task.name != task_name:
        analysis.problems.append(
            SourceProblem(
                f'Task class {task.class_name} sets name = "{task.name}", but the task is '
                f'registered as "{task_name}"',
                node.lineno,
            )
        )
    if not is_valid_user_task_name(task.name):
        analysis.problems.append(
            SourceProblem(
                f'Task name "{task.name}" must start with a letter and use only letters, digits '
                f"and underscores, up to {MAX_USER_TASK_NAME_LENGTH} characters",
                node.lineno,
            )
        )
    if not node.bases:
        analysis.problems.append(
            SourceProblem(
                f"Task class {task.class_name} must subclass BaseTask or a backend task base class",
                node.lineno,
            )
        )
    declared_backend = _declared_backend(node)
    if declared_backend is not None and declared_backend != backend:
        analysis.problems.append(
            SourceProblem(
                f'Task class {task.class_name} sets backend = "{declared_backend}", but the task '
                f'is registered for backend "{backend}"',
                node.lineno,
            )
        )
    if not analysis.problems:
        analysis.task = task.model_copy(
            update={"file_path": user_task_file_path(backend, task.name)}
        )
    return analysis


def _module_class(module: ast.Module, class_name: str) -> ast.ClassDef | None:
    """The last module-level class named ``class_name``, as Python binds it."""
    found = None
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            found = node
    return found


def _declared_backend(node: ast.ClassDef) -> str | None:
    """The literal ``backend`` the class body assigns last, or ``None``."""
    backend = None
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            if item.target.id == "backend":
                backend = extract_string_value(item.value)
        elif isinstance(item, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "backend" for target in item.targets
        ):
            backend = extract_string_value(item.value)
    return backend
