"""The Pi chat bridge and the chat services around it are in no import cycle, checked with ``ast``.

``runtime_presentation`` owns the ``EvaluationRecorder`` protocol the relay reports to, so
``pi_chat.streaming`` depends on it and never the other way round, and the legacy NDJSON
adapter (``pi_runtime_legacy``) is gone. The import graph covers every module under
``src/qdash/api``, so a cycle through an intermediate helper counts, and no strongly
connected component of it may contain a guarded module. Every import counts: imports under
``TYPE_CHECKING``, imports inside functions, relative imports, and the package ``__init__``
modules Python initializes before an imported module.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Container, Iterator


SRC_ROOT = Path(__file__).resolve().parents[2] / "src"
API_ROOT = SRC_ROOT / "qdash" / "api"
SERVICES = "qdash.api.services"
AGENT = f"{SERVICES}.agent"
# Modules that may share no import cycle with any module, each with its children.
GUARDED_MODULES = (
    f"{AGENT}.chat",
    f"{AGENT}.pi_chat",
    f"{AGENT}.triage",
    f"{AGENT}.runtime_presentation",
)
# Name prefixes guarded the same way, for modules that sit beside a guarded package. The
# chat modules now all live in ``chat/``, so none is needed.
GUARDED_PREFIXES: tuple[str, ...] = ()


def _module_name(path: Path) -> str:
    parts = path.relative_to(SRC_ROOT).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _api_sources() -> dict[str, tuple[str, bool]]:
    """Every module under ``src/qdash/api``: its source and whether it is a package."""
    return {
        _module_name(path): (path.read_text(encoding="utf-8"), path.name == "__init__.py")
        for path in sorted(API_ROOT.rglob("*.py"))
    }


def _is_guarded(module: str, guarded: tuple[str, ...], prefixes: tuple[str, ...] = ()) -> bool:
    if module.startswith(prefixes):
        return True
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
    importer: ``from pkg import name`` in ``pkg.core`` reads what ``pkg/__init__.py``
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


def import_cycles(sources: dict[str, tuple[str, bool]]) -> list[list[str]]:
    """The strongly connected components of more than one module."""
    return [
        component
        for component in strongly_connected_components(import_graph(sources))
        if len(component) > 1
    ]


def guarded_cycles(
    sources: dict[str, tuple[str, bool]],
    guarded: tuple[str, ...],
    prefixes: tuple[str, ...] = (),
) -> list[list[str]]:
    """The import cycles that contain a guarded module, one of its children, or a prefix match."""
    return [
        component
        for component in import_cycles(sources)
        if any(_is_guarded(module, guarded, prefixes) for module in component)
    ]


def test_pi_chat_and_chat_services_are_in_no_api_import_cycle() -> None:
    sources = _api_sources()

    assert {
        f"{AGENT}.pi_chat",
        f"{AGENT}.pi_chat.streaming",
        f"{AGENT}.pi_chat.planner",
        f"{AGENT}.chat",
        f"{AGENT}.chat.runtime_target",
        f"{AGENT}.chat.share_service",
        f"{AGENT}.chat.types",
        f"{AGENT}.chat.transcript",
        f"{AGENT}.chat.turn_runs",
        f"{AGENT}.chat.task_opening",
        f"{AGENT}.triage",
        f"{AGENT}.triage.chat",
        f"{AGENT}.triage.run_service",
        f"{AGENT}.triage.execution_service",
        f"{AGENT}.runtime_presentation",
    } <= set(sources), "the guarded modules moved; update GUARDED_MODULES"
    assert _is_guarded(f"{AGENT}.chat.share_service", GUARDED_MODULES, GUARDED_PREFIXES)
    assert _is_guarded(f"{AGENT}.triage.chat", GUARDED_MODULES, GUARDED_PREFIXES)
    assert not _is_guarded(f"{AGENT}.chatter", GUARDED_MODULES, GUARDED_PREFIXES)
    assert guarded_cycles(sources, GUARDED_MODULES, GUARDED_PREFIXES) == []


def test_the_legacy_ndjson_adapter_is_gone() -> None:
    services = SRC_ROOT / "qdash" / "api" / "services"
    assert (services / "pi_runtime_legacy.py").exists() is False
    assert (services / "agent" / "pi_runtime_legacy.py").exists() is False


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
    """``chat.a`` importing ``rt.leaf`` initializes ``rt``, whose ``__init__`` reaches back."""
    sources = {
        "chat": ("", True),
        "chat.a": ("from rt.leaf import thing\n", False),
        "rt": ("from rt.core import Core\n", True),
        "rt.core": ("from chat.a import step\n", False),
        "rt.leaf": ("", False),
    }

    assert import_cycles(sources) == [["chat.a", "rt", "rt.core"]]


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


def test_guarded_cycles_match_guarded_packages_and_the_prefix() -> None:
    sources = {
        "svc": ("", True),
        "svc.chat_types": ("from svc.helper import h\n", False),
        "svc.helper": ("from svc.chat_types import t\n", False),
        "svc.pi": ("", True),
        "svc.pi.a": ("from svc.mid import m\n", False),
        "svc.mid": ("from svc.pi.a import a\n", False),
        "svc.other_x": ("from svc.other_y import y\n", False),
        "svc.other_y": ("from svc.other_x import x\n", False),
    }

    assert guarded_cycles(sources, ("svc.pi",), ("svc.chat_",)) == [
        ["svc.chat_types", "svc.helper"],
        ["svc.mid", "svc.pi.a"],
    ]
    assert guarded_cycles(sources, ("svc.unrelated",)) == []


def test_guarded_prefixes_cover_sibling_modules() -> None:
    """``svc.agent_chat`` guards ``svc.agent_chat_share_service`` too; ``svc.runtime`` does not."""
    sources = {
        "svc": ("", True),
        "svc.agent_chat_share_service": ("from svc.helper import h\n", False),
        "svc.helper": ("from svc.agent_chat_share_service import s\n", False),
        "svc.runtime_other": ("from svc.leaf import x\n", False),
        "svc.leaf": ("from svc.runtime_other import y\n", False),
    }

    assert guarded_cycles(sources, ("svc.runtime",), ("svc.agent_chat",)) == [
        ["svc.agent_chat_share_service", "svc.helper"]
    ]
    assert guarded_cycles(sources, ("svc.agent_chat",)) == []
