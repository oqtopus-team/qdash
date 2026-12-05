"""Collect module-level constants from task sources without importing them.

Task parameter defaults often name constants such as ``CALIBRATION_SHOTS`` that a
task module defines or imports. ``ConstantCollector`` reads them statically:

- Assignments: module-level ``NAME = expr`` and ``NAME: T = expr`` statements are
  evaluated with ``evaluate_expression``. They are resolved in passes, so a
  constant may reference one defined later in the module; an assignment whose
  value stays unsupported or unresolved is left out. Chained, tuple, and
  attribute targets are ignored.
- Imports: only ``from <module> import NAME [as ALIAS]`` statements for
  upper-case names are followed. ``import module`` and star imports are ignored.
  An import is skipped when every name it would bind, the alias when given,
  is already defined locally.
  Imported values are published under their alias.
- Absolute imports resolve ``a.b`` to ``<root>/a/b.py`` or
  ``<root>/a/b/__init__.py`` under the first import root that has it. The
  resolved file, after following links, must stay inside that root.
- Relative imports resolve against the directory of the importing module, which
  must be known, and the resolved file must stay inside one of the import roots.
  A level that climbs above the filesystem root is unresolved.
- Unresolved modules, unreadable sources, sources ``ast.parse`` rejects (invalid
  syntax, null bytes, or nesting too deep to parse), files over
  ``MAX_MODULE_SOURCE_BYTES``, and modules more than ``MAX_IMPORT_DEPTH`` imports
  away from the collected module contribute no constants.
- Import cycles stop at the first module that is already on the current import
  chain; the constants found before the cycle are kept.

Imported modules are parsed with ``ast.parse`` only. Nothing is imported, compiled,
or executed, so collecting constants has no side effects beyond reading files.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.api.lib.task_catalog.expressions import (
    EVALUATION_ERRORS,
    SAFE_CONSTANT_TYPES,
    evaluate_expression,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

MAX_MODULE_SOURCE_BYTES: Final = 1_000_000
MAX_IMPORT_DEPTH: Final = 32

Assignment = tuple[str, ast.expr]


def default_import_roots() -> tuple[Path, ...]:
    """Return the absolute directories on ``sys.path``, resolved and de-duplicated.

    Relative entries such as ``""`` are excluded so the result does not depend on
    the current working directory.
    """
    roots: list[Path] = []
    for entry in sys.path:
        path = Path(entry)
        if not path.is_absolute() or not path.is_dir():
            continue
        resolved = path.resolve()
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def split_module_body(module: ast.Module) -> tuple[list[Assignment], list[ast.ImportFrom]]:
    """Split a module body into constant assignments and ``from`` imports, in order."""
    assignments: list[Assignment] = []
    imports: list[ast.ImportFrom] = []
    for node in module.body:
        if isinstance(node, ast.ImportFrom):
            if node.module is not None:
                imports.append(node)
        elif isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                assignments.append((node.targets[0].id, node.value))
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            assignments.append((node.target.id, node.value))
    return assignments, imports


def resolve_assignments(assignments: Sequence[Assignment], namespace: dict[str, object]) -> None:
    """Evaluate ``assignments`` into ``namespace`` until no further one resolves."""
    pending = list(assignments)
    while pending:
        unresolved: list[Assignment] = []
        progress = False
        for name, value_node in pending:
            try:
                value = evaluate_expression(value_node, namespace)
            except EVALUATION_ERRORS:
                unresolved.append((name, value_node))
                continue
            if isinstance(value, SAFE_CONSTANT_TYPES):
                namespace[name] = value
                progress = True
        if not progress:
            return
        pending = unresolved


def requested_constant_names(node: ast.ImportFrom) -> list[ast.alias]:
    """Return the upper-case names a ``from`` import requests."""
    return [alias for alias in node.names if alias.name.isupper()]


def module_file_candidates(base: Path, module: str) -> tuple[Path, Path]:
    """Return the module file and package ``__init__`` paths of ``module`` under ``base``."""
    parts = Path(*module.split("."))
    return base / parts.with_suffix(".py"), base / parts / "__init__.py"


def relative_import_base(origin: Path, level: int) -> Path | None:
    """Return the directory a level-``level`` relative import starts from, if any."""
    base = origin.parent
    for _ in range(level - 1):
        if base.parent == base:
            return None
        base = base.parent
    return base


def is_within(path: Path, roots: Iterable[Path]) -> bool:
    """Return whether ``path`` is inside one of ``roots``."""
    return any(path.is_relative_to(root) for root in roots)


@dataclass
class ConstantCollector:
    """Collect constants from a module and the modules it imports, statically.

    Parameters
    ----------
    import_roots : Sequence[Path]
        Directories absolute imports are searched in, in order, and relative
        imports must stay inside. Use ``default_import_roots()`` plus the task
        base directory for task sources.

    """

    import_roots: Sequence[Path]
    _roots: tuple[Path, ...] = field(init=False, repr=False)
    _parsed: dict[Path, ast.Module | None] = field(init=False, repr=False, default_factory=dict)

    def __post_init__(self) -> None:
        self._roots = tuple(root.resolve() for root in self.import_roots)

    def collect(self, module: ast.Module, origin: Path | None = None) -> dict[str, object]:
        """Return the constants ``module`` defines or imports.

        Parameters
        ----------
        module : ast.Module
            Parsed module to read.
        origin : Path | None
            File the module was read from. Relative imports are unresolved
            without it.

        """
        visited = frozenset({origin.resolve()}) if origin is not None else frozenset()
        return self._collect(module, origin, visited)

    def resolve_import(self, node: ast.ImportFrom, origin: Path | None) -> Path | None:
        """Return the confined source file a ``from`` import refers to, if any."""
        if node.module is None:
            return None
        if node.level:
            return self._resolve_relative(node.module, node.level, origin)
        return self._resolve_absolute(node.module)

    def _collect(
        self, module: ast.Module, origin: Path | None, visited: frozenset[Path]
    ) -> dict[str, object]:
        assignments, imports = split_module_body(module)
        namespace: dict[str, object] = {}
        resolve_assignments(assignments, namespace)
        for node in imports:
            self._import_constants(node, origin, visited, namespace)
        resolve_assignments(assignments, namespace)
        return namespace

    def _import_constants(
        self,
        node: ast.ImportFrom,
        origin: Path | None,
        visited: frozenset[Path],
        namespace: dict[str, object],
    ) -> None:
        requested = requested_constant_names(node)
        if not requested or all((alias.asname or alias.name) in namespace for alias in requested):
            return
        source_path = self.resolve_import(node, origin)
        if source_path is None or source_path in visited or len(visited) > MAX_IMPORT_DEPTH:
            return
        imported_module = self.parse_module(source_path)
        if imported_module is None:
            return
        imported = self._collect(imported_module, source_path, visited | {source_path})
        for alias in requested:
            value = imported.get(alias.name)
            if value is not None:
                namespace[alias.asname or alias.name] = value

    def _resolve_absolute(self, module: str) -> Path | None:
        for root in self._roots:
            for candidate in module_file_candidates(root, module):
                if candidate.is_file():
                    resolved = candidate.resolve()
                    return resolved if resolved.is_relative_to(root) else None
        return None

    def _resolve_relative(self, module: str, level: int, origin: Path | None) -> Path | None:
        if origin is None:
            return None
        base = relative_import_base(origin, level)
        if base is None:
            return None
        for candidate in module_file_candidates(base, module):
            if candidate.is_file():
                resolved = candidate.resolve()
                return resolved if is_within(resolved, self._roots) else None
        return None

    def parse_module(self, path: Path) -> ast.Module | None:
        """Return the cached parse of a confined source file, or ``None`` if unreadable."""
        if path not in self._parsed:
            self._parsed[path] = _parse_module_file(path)
        return self._parsed[path]


def _parse_module_file(path: Path) -> ast.Module | None:
    try:
        with path.open("rb") as source:
            data = source.read(MAX_MODULE_SOURCE_BYTES + 1)
        if len(data) > MAX_MODULE_SOURCE_BYTES:
            return None
        return ast.parse(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError, RecursionError, MemoryError):
        return None
