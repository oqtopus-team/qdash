"""``qdash.workflow.core`` is the pure scheduling layer: it imports no runtime.

Planning (:mod:`qdash.workflow.planning`) and execution (:mod:`qdash.workflow.execution`)
build on the core; the core never reaches back into them, into the service layer, into a
database driver, into Prefect or Dask, or into a backend plugin. ``qdash.plugin_sdk`` (pure
contracts) and the standard library are all it may lean on.
"""

from __future__ import annotations

import ast
import importlib
import importlib.abc
import multiprocessing
import sys
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

import pytest
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Callable

T = TypeVar("T")

REPO_ROOT = Path(__file__).resolve().parents[4]
CORE_SOURCES = REPO_ROOT / "src" / "qdash" / "workflow" / "core"
CORE_PACKAGE = "qdash.workflow.core"
FORBIDDEN_IMPORTS = (
    "prefect",
    "dask",
    "distributed",
    "pymongo",
    "bunnet",
    "qdash.calibration",
    "qdash.datamodel",
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.workflow.execution",
    "qdash.workflow.planning",
    "qdash.workflow.service",
    "qdash.workflow.backends",
    "qdash_qubex",
    "qdash_qm",
    "qdash_",
)
CORE_MODULES = {
    "__init__.py",
    "conditions.py",
    "crosstalk.py",
    "dependencies.py",
    "operation.py",
    "parameters.py",
    "plan.py",
    "policy.py",
    "resources.py",
    "scheduler.py",
}


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    """Every module ``path`` imports, with its line, relative imports resolved."""
    package = CORE_PACKAGE.split(".")
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                parent = node.module or ""
            else:
                anchor = package[: len(package) - (node.level - 1)]
                parent = ".".join(anchor if node.module is None else [*anchor, node.module])
            found.append((node.lineno, parent))
            found += [(node.lineno, f"{parent}.{alias.name}") for alias in node.names]
    return found


def _forbidden(module: str) -> bool:
    return any(
        module == prefix or module.startswith(prefix if prefix.endswith("_") else f"{prefix}.")
        for prefix in FORBIDDEN_IMPORTS
    )


def test_the_scan_sees_every_core_module() -> None:
    scanned = {path.name for path in CORE_SOURCES.rglob("*.py")}

    # A new core module must be scanned too; a removed one must leave this list.
    assert scanned == CORE_MODULES


@pytest.mark.parametrize("module", sorted(CORE_MODULES))
def test_a_core_module_imports_no_runtime_layer(module: str) -> None:
    path = CORE_SOURCES / module
    violations = [
        f"{module}:{line} imports {name}"
        for line, name in _imported_modules(path)
        if _forbidden(name)
    ]

    assert not violations, (
        "qdash.workflow.core must stay a pure scheduling layer; move the code to "
        "qdash.workflow.planning or qdash.workflow.execution:\n" + "\n".join(violations)
    )


@pytest.mark.parametrize(
    "name",
    [
        "prefect",
        "dask.distributed",
        "pymongo.collection",
        "qdash.workflow.execution.session",
        "qdash.workflow.planning",
        "qdash.workflow.service.session",
        "qdash_qubex.backend",
        "qdash_qm",
    ],
)
def test_the_boundary_refuses_each_runtime_layer(name: str) -> None:
    assert _forbidden(name)


@pytest.mark.parametrize(
    "name", ["qdash.plugin_sdk", "qdash.workflow.core.operation", "collections.abc", "prefects"]
)
def test_the_boundary_allows_contracts_and_the_standard_library(name: str) -> None:
    assert not _forbidden(name)


RUNTIME_LAYERS = (
    "prefect",
    "dask",
    "distributed",
    "pymongo",
    "qdash.workflow.execution",
    "qdash.workflow.planning",
    "qdash.workflow.service",
    "qdash.workflow.backends",
)
"""What a plain import of the core must leave unloaded."""


def _is_runtime(module: str) -> bool:
    return any(module == layer or module.startswith(f"{layer}.") for layer in RUNTIME_LAYERS)


def _modules_loaded_with_the_core() -> list[str]:
    """Import the core as any caller does, ``qdash.workflow``'s own initializer included,
    and list every module loaded. Runs in a fresh process."""
    importlib.import_module(CORE_PACKAGE)
    scheduler = importlib.import_module(CORE_PACKAGE).Scheduler
    assert scheduler.__module__ == f"{CORE_PACKAGE}.scheduler"
    return sorted(sys.modules)


class _RefusePrefect(importlib.abc.MetaPathFinder):
    """Fails every import of Prefect, as on a host that does not have it."""

    @override
    def find_spec(self, fullname: str, path: object, target: object = None) -> None:
        if fullname == "prefect" or fullname.startswith("prefect."):
            msg = f"No module named {fullname!r} (refused by the test)"
            raise ModuleNotFoundError(msg)


def _scheduler_without_prefect() -> str:
    """``from qdash.workflow.core import Scheduler`` with Prefect impossible to import; the
    class's module, or the import error. Runs in a fresh process."""
    sys.meta_path.insert(0, _RefusePrefect())
    try:
        scheduler = importlib.import_module(CORE_PACKAGE).Scheduler
    except ImportError as error:
        return f"ImportError: {error}"
    return str(scheduler.__module__)


def _in_a_fresh_process(probe: Callable[[], T]) -> T:
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        return pool.apply(probe)


def test_importing_the_core_loads_no_runtime_layer() -> None:
    loaded = set(_in_a_fresh_process(_modules_loaded_with_the_core))

    assert "qdash.workflow.core.scheduler" in loaded
    assert sorted(name for name in loaded if _is_runtime(name)) == []
    assert sorted(name for name in loaded if _forbidden(name)) == []
    assert sorted(
        name
        for name in loaded
        if name.startswith("qdash.") and not name.startswith((CORE_PACKAGE, "qdash.plugin_sdk"))
    ) == ["qdash.workflow"]


def test_the_core_imports_where_prefect_cannot() -> None:
    assert _in_a_fresh_process(_scheduler_without_prefect) == f"{CORE_PACKAGE}.scheduler"


def test_the_workflow_package_still_exports_its_public_api() -> None:
    workflow = importlib.import_module("qdash.workflow")

    for name in workflow.__all__:
        assert getattr(workflow, name) is not None, name
    missing = "Missing"
    with pytest.raises(AttributeError, match="no attribute 'Missing'"):
        getattr(workflow, missing)
