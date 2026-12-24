"""The agent, calibration-session, calibration-audit and run-ledger services are in no import cycle.

Checked with ``ast``. The agent services live under ``services/agent/`` and the calibration
core never imports them (``test_api_import_boundaries.py``). The agent-session reads the
calibration session shares (``calibration_session.agent_gate``) and the session records sit
at the bottom, the calibration-session reservations below both the agent session lifecycle
and the calibration session service, and the run ledger and the candidate commits each
depend on a private structural protocol of the service that drives them instead of
importing it. The import graph covers every module under ``src/qdash/api``, so a cycle
through an intermediate helper counts, and no strongly connected component of it may contain
a guarded service module. Every import counts: imports under ``TYPE_CHECKING``, imports
inside functions, relative imports, and the package ``__init__`` modules Python initializes
before an imported module.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Container, Iterable, Iterator


SRC_ROOT = Path(__file__).resolve().parents[2] / "src"
API_ROOT = SRC_ROOT / "qdash" / "api"
SERVICES = "qdash.api.services"
# Service modules and packages, by the first name component below ``qdash.api.services``,
# that may share no import cycle with any module, each with its children.
GUARDED_NAMES = (
    "agent",
    "calibration_audit",
    "calibration_run_state",
    "calibration_session",
    "run_ledger",
)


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


def _guarded_modules(sources: Iterable[str]) -> tuple[str, ...]:
    """The guarded service modules and packages among ``sources``, by their full names."""
    names = {
        module.removeprefix(f"{SERVICES}.").split(".")[0]
        for module in sources
        if module.startswith(f"{SERVICES}.")
    }
    return tuple(sorted(f"{SERVICES}.{name}" for name in names if name in GUARDED_NAMES))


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
    sources: dict[str, tuple[str, bool]], guarded: tuple[str, ...]
) -> list[list[str]]:
    """The import cycles that contain a guarded module or one of its children."""
    return [
        component
        for component in import_cycles(sources)
        if any(_is_guarded(module, guarded) for module in component)
    ]


def test_agent_calibration_session_and_run_ledger_services_are_in_no_api_import_cycle() -> None:
    sources = _api_sources()
    guarded = _guarded_modules(sources)

    assert {
        "qdash.api.services.agent",
        "qdash.api.services.agent.session",
        "qdash.api.services.agent.session.service",
        "qdash.api.services.agent.session.gate",
        "qdash.api.services.agent.session.records",
        "qdash.api.services.agent.intervention",
        "qdash.api.services.agent.parameter_update",
        "qdash.api.services.agent.candidate_commit",
        "qdash.api.services.calibration_audit",
        "qdash.api.services.calibration_audit.events",
        "qdash.api.services.calibration_audit.records",
        "qdash.api.services.calibration_run_state",
        "qdash.api.services.calibration_session",
        "qdash.api.services.calibration_session.agent_gate",
        "qdash.api.services.calibration_session.reservations",
        "qdash.api.services.calibration_session.service",
        "qdash.api.services.run_ledger",
        "qdash.api.services.run_ledger.ledger",
    } <= set(sources), "the guarded modules moved; update the guard"
    assert guarded == (
        "qdash.api.services.agent",
        "qdash.api.services.calibration_audit",
        "qdash.api.services.calibration_run_state",
        "qdash.api.services.calibration_session",
        "qdash.api.services.run_ledger",
    )
    assert guarded_cycles(sources, guarded) == []


def test_the_flat_agent_and_session_modules_are_gone() -> None:
    """The agent services moved under ``agent/``; the session and audit modules into packages."""
    services = API_ROOT / "services"
    flat = sorted(
        path.name
        for path in services.iterdir()
        if path.name.startswith(("agent_", "calibration_audit_", "calibration_session_"))
        or path.name in {"pi_chat", "evaluation", "chat_types.py", "run_triage_service.py"}
    )

    assert flat == []


def test_the_agent_package_has_no_prefixed_modules() -> None:
    """``agent/`` names its modules without an ``agent_`` prefix and groups chat, session,
    and triage modules into subpackages."""
    agent = API_ROOT / "services" / "agent"
    prefixed = sorted(
        path.name
        for path in agent.iterdir()
        if path.name.startswith(
            ("agent_", "chat_", "run_triage_", "execution_triage_", "task_chat_")
        )
    )

    assert prefixed == []


def test_guarded_modules_are_the_named_service_packages() -> None:
    sources = {
        "qdash.api.services": ("", True),
        "qdash.api.services.agent": ("", True),
        "qdash.api.services.agent.core": ("", False),
        "qdash.api.services.calibration_audit": ("", True),
        "qdash.api.services.calibration_audit.events": ("", False),
        "qdash.api.services.calibration_service": ("", False),
        "qdash.api.services.calibration_run_state": ("", False),
        "qdash.api.services.agent_like": ("", False),
        "qdash.api.services.run_ledger.ledger": ("", False),
        "qdash.api.routers.agent_z": ("", False),
    }

    assert _guarded_modules(sources) == (
        "qdash.api.services.agent",
        "qdash.api.services.calibration_audit",
        "qdash.api.services.calibration_run_state",
        "qdash.api.services.run_ledger",
    )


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
    """``agent.a`` importing ``ledger.leaf`` initializes ``ledger``, whose ``__init__`` reaches back."""
    sources = {
        "agent": ("", True),
        "agent.a": ("from ledger.leaf import thing\n", False),
        "ledger": ("from ledger.core import Core\n", True),
        "ledger.core": ("from agent.a import step\n", False),
        "ledger.leaf": ("", False),
    }

    assert import_cycles(sources) == [["agent.a", "ledger", "ledger.core"]]


def test_detector_finds_a_cycle_through_a_module_outside_the_guarded_packages() -> None:
    """``helper.mid`` is not guarded, but the cycle it closes contains guarded modules."""
    sources = {
        "agent": ("", True),
        "agent.a": ("def run():\n    from helper.mid import call\n", False),
        "helper": ("", True),
        "helper.mid": ("from ledger.core import Core\n", False),
        "ledger": ("", True),
        "ledger.core": ("from agent.a import run\n", False),
        "other": ("", True),
        "other.x": ("from other.y import y\n", False),
        "other.y": ("from other.x import x\n", False),
    }

    assert guarded_cycles(sources, ("agent", "ledger")) == [
        ["agent.a", "helper.mid", "ledger.core"]
    ]
    assert guarded_cycles(sources, ("other.x",)) == [["other.x", "other.y"]]
    assert guarded_cycles(sources, ("helper.other",)) == []


def test_detector_finds_a_submodule_reading_its_own_package_init() -> None:
    """``from pkg import exported`` in ``pkg.core`` reads what ``pkg/__init__.py`` defines."""
    sources = {
        "pkg": ("from pkg.core import Core\n", True),
        "pkg.core": ("from pkg import exported\n", False),
    }

    assert import_graph(sources)["pkg.core"] == {"pkg"}
    assert import_cycles(sources) == [["pkg", "pkg.core"]]


def test_detector_ignores_a_module_importing_a_sibling_of_its_own_package() -> None:
    """``pkg.core`` runs while ``pkg`` initializes, so loading ``pkg.leaf`` adds no edge to ``pkg``."""
    sources = {
        "pkg": ("from pkg.core import Core\n", True),
        "pkg.core": (
            "import pkg.leaf as leaf\nfrom .leaf import thing\nfrom . import leaf as again\n",
            False,
        ),
        "pkg.leaf": ("", False),
    }

    assert import_graph(sources)["pkg.core"] == {"pkg.leaf"}
    assert import_cycles(sources) == []
