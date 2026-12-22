"""The simulator package's modules import each other without cycles.

The graph is built from the source AST, so imports under ``TYPE_CHECKING`` and inside
functions count as edges: a cycle hidden there still couples the modules and returns as a
runtime cycle as soon as one of those imports moves to module level.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import qdash_qubex_emulator.backend.simulator as simulator_package

PACKAGE = "qdash_qubex_emulator.backend.simulator"
PACKAGE_DIR = Path(simulator_package.__file__).parent
INIT = "__init__"

Graph = dict[str, set[str]]


def _module_names() -> set[str]:
    return {path.stem for path in PACKAGE_DIR.glob("*.py")}


def _targets_from_package(names: list[ast.alias], modules: set[str]) -> set[str]:
    """Resolve ``from <package> import a, b`` to submodules, or to ``__init__`` for attributes."""
    return {alias.name if alias.name in modules else INIT for alias in names}


def _submodule(dotted: str, modules: set[str]) -> str | None:
    """Map ``<package>.foo[.bar]`` to ``foo`` when ``foo`` is a module of the package."""
    if not dotted.startswith(f"{PACKAGE}."):
        return None
    head = dotted.removeprefix(f"{PACKAGE}.").split(".", 1)[0]
    return head if head in modules else None


def _absolute_from_module(node: ast.ImportFrom) -> str | None:
    """Resolve the ``from`` part of an import, relative ones against the flat package."""
    if node.level == 0:
        return node.module
    parts = PACKAGE.split(".")
    climb = node.level - 1
    if climb >= len(parts):
        return None
    base = ".".join(parts[: len(parts) - climb])
    return base if node.module is None else f"{base}.{node.module}"


def _import_targets(node: ast.Import | ast.ImportFrom, modules: set[str]) -> set[str]:
    if isinstance(node, ast.Import):
        targets: set[str] = set()
        for alias in node.names:
            if alias.name == PACKAGE:
                targets.add(INIT)
            elif (target := _submodule(alias.name, modules)) is not None:
                targets.add(target)
        return targets

    resolved = _absolute_from_module(node)
    if resolved is None:
        return set()
    if resolved == PACKAGE:
        return _targets_from_package(node.names, modules)
    if (target := _submodule(resolved, modules)) is not None:
        return {target}
    # ``from <ancestor> import simulator`` imports the package itself.
    return {INIT for alias in node.names if f"{resolved}.{alias.name}" == PACKAGE}


def _source_edges(source: str, modules: set[str]) -> set[str]:
    """Collect every intra-package import, including ``TYPE_CHECKING`` and function bodies."""
    edges: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            edges |= _import_targets(node, modules)
    return edges


def _import_graph() -> Graph:
    modules = _module_names()
    return {
        module: _source_edges((PACKAGE_DIR / f"{module}.py").read_text(encoding="utf-8"), modules)
        for module in modules
    }


def _cycles(graph: Graph) -> list[list[str]]:
    """Multi-module strongly connected components plus modules that import themselves."""
    return sorted(
        sorted(component)
        for component in _strongly_connected_components(graph)
        if len(component) > 1 or next(iter(component)) in graph[next(iter(component))]
    )


def _strongly_connected_components(graph: Graph) -> list[set[str]]:
    """Tarjan's algorithm."""
    index: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[set[str]] = []

    def visit(node: str) -> None:
        index[node] = lowlink[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for successor in sorted(graph[node]):
            if successor not in index:
                visit(successor)
                lowlink[node] = min(lowlink[node], lowlink[successor])
            elif successor in on_stack:
                lowlink[node] = min(lowlink[node], index[successor])
        if lowlink[node] == index[node]:
            component: set[str] = set()
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.add(member)
                if member == node:
                    break
            components.append(component)

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return components


def test_graph_sees_the_package_imports() -> None:
    graph = _import_graph()

    assert "simulation" in graph
    assert {"calibration", "session", "results"} <= graph["simulation"]
    assert "plotting" in graph["results"]


def test_simulator_modules_have_no_import_cycles() -> None:
    assert _cycles(_import_graph()) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("from . import results", {"results"}, id="relative-package"),
        pytest.param(
            "from .simulation import QubexEmulatorExperiment", {"simulation"}, id="relative-module"
        ),
        pytest.param("from . import not_a_module", {INIT}, id="relative-package-attribute"),
        pytest.param("from ..simulator import simulation", {"simulation"}, id="parent-package"),
        pytest.param(
            "from ..simulator.simulation import QubexEmulatorExperiment",
            {"simulation"},
            id="parent-module",
        ),
        pytest.param("from ...backend.simulator import results", {"results"}, id="grandparent"),
        pytest.param("from .. import simulator", {INIT}, id="parent-imports-package"),
        pytest.param("from .. import tasks", set(), id="parent-sibling-package"),
        pytest.param("from ......... import anything", set(), id="escapes-package-tree"),
        pytest.param(
            "import qdash_qubex_emulator.backend.simulator.simulation",
            {"simulation"},
            id="absolute-import",
        ),
        pytest.param(
            "from qdash_qubex_emulator.backend.simulator import results",
            {"results"},
            id="absolute-from-package",
        ),
        pytest.param(
            "from qdash_qubex_emulator.backend.simulator.results import _EmulatedCalibNote",
            {"results"},
            id="absolute-from-module",
        ),
        pytest.param(
            "from qdash_qubex_emulator.backend import simulator",
            {INIT},
            id="absolute-from-parent",
        ),
        pytest.param("from qdash_qubex_emulator.device import X", set(), id="outside-package"),
        pytest.param(
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from .simulation import QubexEmulatorExperiment\n",
            {"simulation"},
            id="type-checking-block",
        ),
        pytest.param(
            "def build() -> None:\n    from .results import _EmulatedCalibNote\n",
            {"results"},
            id="function-local",
        ),
    ],
)
def test_source_edges_resolve_intra_package_imports(source: str, expected: set[str]) -> None:
    modules = {INIT, "simulation", "results", "plotting"}

    assert _source_edges(source, modules) == expected


@pytest.mark.parametrize(
    ("graph", "expected"),
    [
        pytest.param({"a": {"b"}, "b": {"a"}}, [["a", "b"]], id="two-module-cycle"),
        pytest.param(
            {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}},
            [["a", "b", "c"]],
            id="three-module-cycle",
        ),
        pytest.param({"a": {"a", "b"}, "b": set()}, [["a"]], id="self-loop"),
        pytest.param({"a": {"b"}, "b": {"c"}, "c": set()}, [], id="acyclic"),
    ],
)
def test_cycles_reports_multi_module_cycles_and_self_loops(
    graph: Graph, expected: list[list[str]]
) -> None:
    assert _cycles(graph) == expected
