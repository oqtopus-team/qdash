"""The runtime steps and the calibration runtime are in no import cycle, checked with ``ast``.

Steps and the step runtime's barriers depend on the ``StepRuntime`` protocol in
``qdash.workflow.execution.barriers.step_runtime``, and pipelines run from
``qdash.workflow.service.spec_runner``, above both. The runtime's lifecycle module
(``execution_lifecycle``) annotates the ``CalibrationRuntime`` it receives under
``TYPE_CHECKING``; that one typing-only edge (:data:`TYPING_ONLY_EDGES`) is the only one
left out. The import graph covers every module under ``src/qdash/workflow``, so a cycle
through an intermediate helper counts, and no strongly connected component of it may
contain a module of the service's barriers package, the runtime package or the plan approval
module.
Every import counts: imports under ``TYPE_CHECKING``, imports inside functions, relative
imports, and the package ``__init__`` modules Python initializes before an imported module.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.workflow.execution.barriers.step_runtime import StepRuntime
from qdash.workflow.service.runtime import CalibrationRuntime

if TYPE_CHECKING:
    from collections.abc import Container, Iterator


SRC_ROOT = Path(__file__).resolve().parents[4] / "src"
WORKFLOW_ROOT = SRC_ROOT / "qdash" / "workflow"
# Packages and modules that may share no import cycle with any module, each with its children.
GUARDED_MODULES = (
    "qdash.workflow.service.barriers",
    "qdash.workflow.service.runtime",
    "qdash.workflow.service.plan_approval",
)


TYPING_ONLY_EDGES = frozenset(
    {("qdash.workflow.service.execution_lifecycle", "qdash.workflow.service.runtime")}
)
"""Edges a guarded cycle may use: the runtime calls its lifecycle functions, which only name
the runtime's type."""


def _module_name(path: Path) -> str:
    parts = path.relative_to(SRC_ROOT).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _workflow_sources() -> dict[str, tuple[str, bool]]:
    """Every module under ``src/qdash/workflow``: its source and whether it is a package."""
    return {
        _module_name(path): (path.read_text(encoding="utf-8"), path.name == "__init__.py")
        for path in sorted(WORKFLOW_ROOT.rglob("*.py"))
    }


def _is_guarded(module: str, guarded: tuple[str, ...]) -> bool:
    return any(module == name or module.startswith(f"{name}.") for name in guarded)


def _ancestors(module: str) -> list[str]:
    """The packages Python initializes before ``module``, outermost first."""
    parts = module.split(".")
    return [".".join(parts[:index]) for index in range(1, len(parts))]


def _imported_modules(
    source: str, module: str, *, is_package: bool, known: Container[str]
) -> Iterator[str]:
    """The module each import anywhere in ``source`` explicitly loads.

    ``import a.b`` loads ``a.b``. ``from base import name`` loads the submodule
    ``base.name`` when ``known`` has it, and otherwise ``base`` itself, whose ``name``
    attribute it reads; ``from base import *`` loads ``base``. Relative imports resolve
    against the importing module's package. The packages above each loaded module are
    left to the caller: Python only initializes them on the way.
    """
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                anchor = package.split(".")
                if node.level > 1:
                    anchor = anchor[: -(node.level - 1)]
                base = ".".join([*anchor, *([] if node.module is None else [node.module])])
            for alias in node.names:
                submodule = f"{base}.{alias.name}" if base else alias.name
                if alias.name != "*" and submodule in known:
                    yield submodule
                elif base:
                    yield base


def import_graph(sources: dict[str, tuple[str, bool]]) -> dict[str, set[str]]:
    """The tracked modules each of ``sources`` imports, from name to ``(source, is_package)``.

    An explicitly imported module is always an edge, even a package enclosing the
    importer: ``from rt import name`` in ``rt.core`` reads what ``rt/__init__.py``
    defines. Importing ``a.b.c`` also initializes ``a`` and ``a.b`` first, so it depends on
    each tracked package above the imported module too, except the packages enclosing
    the importer, which are already initializing when it runs.
    """
    graph: dict[str, set[str]] = {}
    for module, (source, is_package) in sources.items():
        enclosing = {module, *_ancestors(module)}
        targets: set[str] = set()
        for imported in _imported_modules(source, module, is_package=is_package, known=sources):
            if imported in sources and imported != module:
                targets.add(imported)
            targets.update(
                ancestor
                for ancestor in _ancestors(imported)
                if ancestor in sources and ancestor not in enclosing
            )
        graph[module] = targets
    return graph


def strongly_connected_components(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan's algorithm, iterative so deep graphs cannot exhaust the recursion limit."""
    index: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    for root in sorted(graph):
        if root in index:
            continue
        index[root] = lowlink[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work: list[tuple[str, Iterator[str]]] = [(root, iter(sorted(graph[root])))]
        while work:
            node, successors = work[-1]
            for successor in successors:
                if successor not in index:
                    index[successor] = lowlink[successor] = len(index)
                    stack.append(successor)
                    on_stack.add(successor)
                    work.append((successor, iter(sorted(graph[successor]))))
                    break
                if successor in on_stack:
                    lowlink[node] = min(lowlink[node], index[successor])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])
                if lowlink[node] == index[node]:
                    component: list[str] = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component.append(member)
                        if member == node:
                            break
                    components.append(sorted(component))
    return components


def import_cycles(
    sources: dict[str, tuple[str, bool]], exempt: frozenset[tuple[str, str]] = frozenset()
) -> list[list[str]]:
    """The strongly connected components of more than one module, without the ``exempt``
    ``(importer, imported)`` edges."""
    graph = {
        module: {target for target in targets if (module, target) not in exempt}
        for module, targets in import_graph(sources).items()
    }
    return [component for component in strongly_connected_components(graph) if len(component) > 1]


def guarded_cycles(
    sources: dict[str, tuple[str, bool]],
    guarded: tuple[str, ...],
    exempt: frozenset[tuple[str, str]] = frozenset(),
) -> list[list[str]]:
    """The import cycles that contain a guarded module or one of its children."""
    return [
        component
        for component in import_cycles(sources, exempt)
        if any(_is_guarded(module, guarded) for module in component)
    ]


def test_steps_runtime_and_plan_approval_are_in_no_workflow_import_cycle() -> None:
    sources = _workflow_sources()

    assert {
        "qdash.workflow.service.barriers",
        "qdash.workflow.service.barriers.base",
        "qdash.workflow.service.runtime",
        "qdash.workflow.service.plan_approval",
        "qdash.workflow.service.spec_runner",
        "qdash.workflow.execution.barriers.parallel_tasks",
    } <= set(sources), "the guarded modules moved; update GUARDED_MODULES"
    assert guarded_cycles(sources, GUARDED_MODULES, TYPING_ONLY_EDGES) == []
    for importer, imported in TYPING_ONLY_EDGES:
        source, _ = sources[importer]
        assert _imports_only_for_typing(source, imported), (importer, imported)


def _imports_only_for_typing(source: str, module: str) -> bool:
    """Whether every import of ``module`` in ``source`` sits in an ``if TYPE_CHECKING:`` block."""
    tree = ast.parse(source)
    typing_only = {
        id(node)
        for block in ast.walk(tree)
        if isinstance(block, ast.If)
        and isinstance(block.test, ast.Name)
        and block.test.id == "TYPE_CHECKING"
        for node in block.body
    }
    imports = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == module
    ]
    return bool(imports) and all(id(node) in typing_only for node in imports)


def test_detector_finds_a_type_checking_cycle() -> None:
    sources = {
        "pkg": ("", True),
        "pkg.a": ("from pkg.b import thing\n", False),
        "pkg.b": (
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg.a import other\n",
            False,
        ),
    }

    assert import_cycles(sources) == [["pkg.a", "pkg.b"]]


def test_detector_finds_a_function_local_cycle() -> None:
    sources = {
        "pkg": ("", True),
        "pkg.a": ("from . import b\n", False),
        "pkg.b": ("def load():\n    import pkg.a\n", False),
    }

    assert import_cycles(sources) == [["pkg.a", "pkg.b"]]


def test_detector_finds_a_cycle_through_an_imported_package_init() -> None:
    """``steps.a`` importing ``rt.leaf`` initializes ``rt``, whose ``__init__`` reaches back."""
    sources = {
        "steps": ("", True),
        "steps.a": ("from rt.leaf import thing\n", False),
        "rt": ("from rt.core import Core\n", True),
        "rt.core": ("from steps.a import step\n", False),
        "rt.leaf": ("", False),
    }

    assert import_cycles(sources) == [["rt", "rt.core", "steps.a"]]


def test_detector_finds_a_cycle_through_a_module_outside_the_guarded_packages() -> None:
    """``helper.mid`` is not guarded, but the cycle it closes contains guarded modules."""
    sources = {
        "steps": ("", True),
        "steps.a": ("def run():\n    from helper.mid import call\n", False),
        "helper": ("", True),
        "helper.mid": ("from rt.core import Core\n", False),
        "rt": ("", True),
        "rt.core": ("from steps.a import run\n", False),
        "other": ("", True),
        "other.x": ("from other.y import y\n", False),
        "other.y": ("from other.x import x\n", False),
    }

    assert guarded_cycles(sources, ("steps", "rt")) == [["helper.mid", "rt.core", "steps.a"]]
    assert guarded_cycles(sources, ("other.x",)) == [["other.x", "other.y"]]
    assert guarded_cycles(sources, ("helper.other",)) == []


def test_detector_finds_a_submodule_reading_its_own_package_init() -> None:
    """``from rt import exported`` in ``rt.core`` reads what ``rt/__init__.py`` defines."""
    sources = {
        "rt": ("from rt.core import Core\n", True),
        "rt.core": ("from rt import exported\n", False),
    }

    assert import_graph(sources)["rt.core"] == {"rt"}
    assert import_cycles(sources) == [["rt", "rt.core"]]


def test_detector_ignores_a_module_importing_a_sibling_of_its_own_package() -> None:
    """``rt.core`` runs while ``rt`` initializes, so loading the submodule ``rt.leaf`` adds no edge."""
    sources = {
        "rt": ("from rt.core import Core\n", True),
        "rt.core": (
            "import rt.leaf as leaf\nfrom .leaf import thing\nfrom . import leaf as again\n",
            False,
        ),
        "rt.leaf": ("", False),
    }

    assert import_graph(sources)["rt.core"] == {"rt.leaf"}
    assert import_cycles(sources) == []


def _as_step_runtime(runtime: CalibrationRuntime) -> StepRuntime:
    return runtime


def test_execution_runtime_provides_the_step_runtime_methods() -> None:
    """``ty`` checks the conversion above; this catches a renamed runtime method early."""
    members = {
        name
        for name, value in vars(StepRuntime).items()
        if not name.startswith("_") and (callable(value) or isinstance(value, property))
    }

    assert members
    assert sorted(name for name in members if not hasattr(CalibrationRuntime, name)) == []
