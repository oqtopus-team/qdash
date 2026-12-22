"""Task modules never import the ``qdash_qubex.tasks`` package or its registry.

``qdash_qubex/tasks/__init__.py`` imports :mod:`qdash_qubex.tasks.registry`, which imports every
task module. A task module that imports a name from the package itself, such as
``from qdash_qubex.tasks import params``, or imports the registry closes a cycle back to the
package ``__init__``. Shared code a task needs lives outside the package (``qdash_qubex.params``)
or is imported from its own submodule (``qdash_qubex.tasks.base``). The check reads sources
statically, so it needs neither ``qubex`` nor a working import of the tasks.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import qdash_qubex

PACKAGE_ROOT = Path(qdash_qubex.__file__).resolve().parent
TASKS_DIR = PACKAGE_ROOT / "tasks"
TASKS_PACKAGE = "qdash_qubex.tasks"
REGISTRY_MODULE = f"{TASKS_PACKAGE}.registry"


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_ROOT.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _package_of(path: Path) -> str:
    name = _module_name(path)
    return name if path.name == "__init__.py" else name.rpartition(".")[0]


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """Return ``(line, module)`` for each module an import statement makes the file depend on.

    ``from pkg import name`` depends on ``pkg`` itself: it runs ``pkg/__init__.py`` and reads
    ``name`` from it, which is what forms the cycle even when ``name`` is a submodule.
    """
    imports: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imports.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _package_of(path).split(".")
                base = base[: len(base) - (node.level - 1)]
                module = ".".join(base if node.module is None else [*base, node.module])
            else:
                module = node.module or ""
            imports.append((node.lineno, module))
    return imports


def _task_modules() -> list[Path]:
    return sorted(path for path in TASKS_DIR.rglob("*.py") if path != TASKS_DIR / "__init__.py")


def test_task_modules_are_found() -> None:
    names = {_module_name(path) for path in _task_modules()}

    assert REGISTRY_MODULE in names
    assert "qdash_qubex.tasks._runtime.context_restore" in names
    assert len(names) > 50


@pytest.mark.parametrize("path", _task_modules(), ids=_module_name)
def test_task_module_does_not_import_the_tasks_package(path: Path) -> None:
    offending = [
        f"line {line}: {module}"
        for line, module in _imported_modules(path)
        if module in {TASKS_PACKAGE, REGISTRY_MODULE}
    ]

    assert not offending, (
        f"{_module_name(path)} imports the {TASKS_PACKAGE} package or its registry, "
        f"which imports every task module back: {offending}"
    )


@pytest.mark.parametrize(
    "path",
    [PACKAGE_ROOT / "__init__.py", PACKAGE_ROOT / "params.py"],
    ids=_module_name,
)
def test_shared_task_dependencies_do_not_import_the_tasks(path: Path) -> None:
    offending = [
        module
        for _, module in _imported_modules(path)
        if module == TASKS_PACKAGE or module.startswith(f"{TASKS_PACKAGE}.")
    ]

    assert not offending
