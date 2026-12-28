"""Import boundaries of the API package, checked statically with ``ast``.

Only the database bootstrap in ``qdash.api.db`` imports ``qdash.dbmodel``; every other API
module reaches persistence through ``qdash.repository`` and services. Prefect is imported only by its adapter in ``qdash.api.adapters.prefect``;
services depend on the protocols in ``qdash.api.services.orchestration``, which never imports
the adapter that implements them. Services never import ``qdash.api.dependencies``: the
dependency layer builds services and hands them their collaborators. The database layer in
``qdash.api.db`` sits below both: it never imports ``qdash.api.services`` or
``qdash.api.dependencies``, and the process lifespan that wires them to it lives in
``qdash.api.lifespan``. The calibration core services never import the agent services in
``qdash.api.services.agent``: every module under ``qdash.api.services`` outside that package
stays importable without it, with no allowlist. Imports under
``TYPE_CHECKING`` and inside functions count as imports, relative imports are resolved against
the importing file's package, and ``from package import name`` counts as importing
``package.name`` as well as ``package``.
"""

import ast
import textwrap
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
API_ROOT = SRC_ROOT / "qdash" / "api"
DB_ROOT = API_ROOT / "db"
PREFECT_ADAPTER = API_ROOT / "adapters" / "prefect"
SERVICES_ROOT = API_ROOT / "services"
ORCHESTRATION_PORTS = SERVICES_ROOT / "orchestration.py"
AGENT_SERVICES_ROOT = SERVICES_ROOT / "agent"
AGENT_SERVICES = "qdash.api.services.agent"


def _module_name(path: Path) -> str:
    """The dotted module name of a source file under ``src/``."""
    parts = path.relative_to(SRC_ROOT).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _package_of(module: str, *, is_package: bool) -> str:
    """The package that a relative import in ``module`` starts from."""
    return module if is_package else module.rpartition(".")[0]


def _resolve_from(node: ast.ImportFrom, package: str) -> str:
    """The absolute module an ``ImportFrom`` names, resolving its leading dots."""
    if node.level == 0:
        return node.module or ""
    anchor = package.split(".")
    if node.level > 1:
        anchor = anchor[: -(node.level - 1)]
    return ".".join([*anchor, *([] if node.module is None else [node.module])])


def _imported_modules(source: str, module: str, *, is_package: bool) -> Iterator[tuple[int, str]]:
    """Yield the line and every absolute module name an import in ``source`` may bind.

    ``from base import name`` yields ``base`` and ``base.name``, since ``name`` may be a
    submodule.
    """
    package = _package_of(module, is_package=is_package)
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from(node, package)
            if base:
                yield node.lineno, base
            for alias in node.names:
                if alias.name != "*":
                    yield node.lineno, f"{base}.{alias.name}" if base else alias.name


def _is_module_or_child(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _source_violations(
    source: str, module: str, package: str, *, is_package: bool = False
) -> list[tuple[int, str]]:
    return sorted(
        {
            (line, imported)
            for line, imported in _imported_modules(source, module, is_package=is_package)
            if _is_module_or_child(imported, package)
        }
    )


def _violations(paths: Iterable[Path], package: str) -> list[str]:
    return [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line}: {imported}"
        for path in paths
        for line, imported in _source_violations(
            path.read_text(encoding="utf-8"),
            _module_name(path),
            package,
            is_package=path.name == "__init__.py",
        )
    ]


def _ancestors(module: str) -> list[str]:
    """The packages Python initializes before ``module``, outermost first."""
    parts = module.split(".")
    return [".".join(parts[:index]) for index in range(1, len(parts))]


def _graph_from_sources(sources: dict[str, tuple[str, bool]]) -> dict[str, set[str]]:
    """The modules each of ``sources`` imports, from module name to ``(source, is_package)``.

    Importing ``a.b.c`` first initializes ``a`` and ``a.b``, so an import also depends on
    each package ``__init__`` above the imported module, except the packages that enclose the
    importer: those are already initialized when the importer runs.
    """
    graph: dict[str, set[str]] = {}
    for module, (source, is_package) in sources.items():
        enclosing = {*_ancestors(module), module} if is_package else set(_ancestors(module))
        targets: set[str] = set()
        for _, imported in _imported_modules(source, module, is_package=is_package):
            if imported not in sources:
                continue
            targets.update(
                candidate
                for candidate in (*_ancestors(imported), imported)
                if candidate in sources and candidate not in enclosing
            )
        targets.discard(module)
        graph[module] = targets
    return graph


def _import_graph() -> dict[str, set[str]]:
    """The import graph of every module under ``src/qdash/api``."""
    return _graph_from_sources(
        {
            _module_name(path): (path.read_text(encoding="utf-8"), path.name == "__init__.py")
            for path in sorted(API_ROOT.rglob("*.py"))
        }
    )


def _reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    seen = {start}
    pending = [start]
    while pending:
        for target in graph[pending.pop()]:
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def _import_cycle_through(graph: dict[str, set[str]], module: str) -> set[str]:
    """The modules in the same strongly connected component as ``module``, empty if none."""
    reverse: dict[str, set[str]] = {name: set() for name in graph}
    for source, targets in graph.items():
        for target in targets:
            reverse[target].add(source)
    component = _reachable(graph, module) & _reachable(reverse, module)
    return component if len(component) > 1 else set()


# Modules whose import graph must stay acyclic: the dependency layer that wires services, the
# orchestrator ports, and the Prefect adapter that implements them.
CYCLE_FREE_PACKAGES = (
    "qdash.api.dependencies",
    "qdash.api.services.orchestration",
    "qdash.api.adapters.prefect",
)


def test_wiring_ports_and_prefect_adapter_are_in_no_import_cycle() -> None:
    graph = _import_graph()
    modules = sorted(
        module
        for module in graph
        if any(_is_module_or_child(module, package) for package in CYCLE_FREE_PACKAGES)
    )

    assert modules, "the guarded modules moved; update CYCLE_FREE_PACKAGES"
    assert {
        module: sorted(cycle)
        for module in modules
        if (cycle := _import_cycle_through(graph, module))
    } == {}


def test_cycle_check_follows_package_init_edges() -> None:
    """``a.x`` importing ``a.b.c`` initializes ``a.b``, whose ``__init__`` imports ``a.x``."""
    graph = _graph_from_sources(
        {
            "a": ("", True),
            "a.x": ("def load():\n    from a.b.c import thing\n", False),
            "a.b": ("from a.x import load\n", True),
            "a.b.c": ("", False),
            "a.y": ("from a.b import c\n", False),
        }
    )

    assert _import_cycle_through(graph, "a.x") == {"a.x", "a.b"}
    assert _import_cycle_through(graph, "a.y") == set()


def test_cycle_check_ignores_a_package_importing_its_own_submodule() -> None:
    graph = _graph_from_sources(
        {
            "a": ("", True),
            "a.b": ("from a.b.c import thing\n", True),
            "a.b.c": ("from a.b.d import other\n", False),
            "a.b.d": ("", False),
        }
    )

    assert _import_cycle_through(graph, "a.b") == set()


def test_only_the_db_bootstrap_imports_dbmodel() -> None:
    paths = (path for path in sorted(API_ROOT.rglob("*.py")) if not path.is_relative_to(DB_ROOT))

    assert _violations(paths, "qdash.dbmodel") == []


def test_the_db_bootstrap_is_where_dbmodel_is_imported() -> None:
    """Guards the check above against passing only because the bootstrap moved."""
    assert _violations(sorted(DB_ROOT.rglob("*.py")), "qdash.dbmodel") != []


def test_only_the_prefect_adapter_imports_prefect() -> None:
    paths = (
        path for path in sorted(API_ROOT.rglob("*.py")) if not path.is_relative_to(PREFECT_ADAPTER)
    )

    assert _violations(paths, "prefect") == []


def test_the_prefect_adapter_is_where_prefect_is_imported() -> None:
    """Guards the check above against passing only because the adapter moved."""
    assert _violations(sorted(PREFECT_ADAPTER.rglob("*.py")), "prefect") != []


def test_services_do_not_import_the_dependency_layer() -> None:
    assert _violations(sorted(SERVICES_ROOT.rglob("*.py")), "qdash.api.dependencies") == []


def _core_service_paths() -> list[Path]:
    """Every service module outside the agent services package."""
    return [
        path
        for path in sorted(SERVICES_ROOT.rglob("*.py"))
        if not path.is_relative_to(AGENT_SERVICES_ROOT)
    ]


def test_core_services_do_not_import_the_agent_services() -> None:
    paths = _core_service_paths()

    assert len(paths) > 100, "the core services moved; update _core_service_paths"
    assert _violations(paths, AGENT_SERVICES) == []


def test_the_agent_services_package_holds_the_agent_services() -> None:
    """Guards the check above against passing only because the agent package moved or emptied."""
    modules = {_module_name(path) for path in AGENT_SERVICES_ROOT.rglob("*.py")}

    assert {
        AGENT_SERVICES,
        f"{AGENT_SERVICES}.session",
        f"{AGENT_SERVICES}.session.service",
        f"{AGENT_SERVICES}.chat",
        f"{AGENT_SERVICES}.chat.service",
        f"{AGENT_SERVICES}.intervention",
        f"{AGENT_SERVICES}.parameter_update",
        f"{AGENT_SERVICES}.triage",
        f"{AGENT_SERVICES}.triage.run_service",
        f"{AGENT_SERVICES}.pi_chat",
        f"{AGENT_SERVICES}.evaluation",
    } <= modules


@pytest.mark.parametrize(
    "source",
    [
        "import qdash.api.services.agent.pi_chat",
        "from qdash.api.services.agent import pi_chat",
        "from qdash.api.services.agent.triage import run_service",
        "from qdash.api.services import agent",
        "from qdash.api.services.agent.session.audit import AgentSessionAuditService",
        "from ..agent import pi_chat",
        "from .. import agent",
        """
        def lazy():
            from qdash.api.services.agent.session.gate import pass_execution_gate
        """,
        """
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from qdash.api.services.agent.chat.types import ChatTurn
        """,
    ],
)
def test_scanner_catches_every_form_of_a_core_to_agent_import(source: str) -> None:
    assert (
        _source_violations(
            textwrap.dedent(source),
            "qdash.api.services.calibration_session.service",
            AGENT_SERVICES,
        )
        != []
    )


@pytest.mark.parametrize(
    "source",
    [
        "from qdash.api.services.calibration_session.agent_gate import load_agent_session",
        "from qdash.api.services import agent_like",
        "import qdash.api.services.agentic",
        "from qdash.api.routers import agent",
        "from . import agent_gate",
    ],
)
def test_scanner_allows_core_imports_that_only_look_like_the_agent_package(source: str) -> None:
    assert (
        _source_violations(source, "qdash.api.services.calibration_session.service", AGENT_SERVICES)
        == []
    )


@pytest.mark.parametrize("package", ["qdash.api.services", "qdash.api.dependencies"])
def test_the_db_layer_does_not_import_services_or_the_dependency_layer(package: str) -> None:
    assert _violations(sorted(DB_ROOT.rglob("*.py")), package) == []


DB_SESSION_MODULE = "qdash.api.db.session"


@pytest.mark.parametrize("package", ["qdash.api.services", "qdash.api.dependencies"])
@pytest.mark.parametrize(
    "source",
    [
        "import {package}",
        "from {package} import anything",
        """
        def lifespan():
            from {package} import anything
        """,
        """
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from {package} import anything
        """,
        "from ..{leaf} import anything",
        "from .. import {leaf}",
    ],
)
def test_scanner_catches_every_form_of_an_upward_import_from_the_db_layer(
    source: str, package: str
) -> None:
    code = textwrap.dedent(source).format(package=package, leaf=package.rpartition(".")[2])
    assert _source_violations(code, DB_SESSION_MODULE, package) != []


def test_the_orchestration_ports_do_not_import_their_prefect_adapter() -> None:
    assert _violations([ORCHESTRATION_PORTS], "qdash.api.adapters.prefect") == []


def test_scanner_catches_a_lazy_dependency_layer_import_in_a_service() -> None:
    source = """
    def provider():
        from qdash.api.dependencies import get_task_file_service
    """
    assert _source_violations(
        textwrap.dedent(source), "qdash.api.services.example", "qdash.api.dependencies"
    ) == [(3, "qdash.api.dependencies"), (3, "qdash.api.dependencies.get_task_file_service")]
    assert (
        _source_violations(
            "from ..dependencies import aliases",
            "qdash.api.services.example",
            "qdash.api.dependencies",
        )
        != []
    )


ROUTER_MODULE = "qdash.api.routers.example"


@pytest.mark.parametrize(
    "source",
    [
        "import qdash.dbmodel.identity.user",
        "import qdash.dbmodel as models",
        "from qdash.dbmodel.identity.user import UserDocument",
        "from qdash import dbmodel as models",
        "from ...dbmodel import lookups",
        "from ...dbmodel.identity.user import UserDocument",
        "from ... import dbmodel",
        """
        def handler():
            from qdash import dbmodel
        """,
        """
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from ... import dbmodel
        """,
    ],
)
def test_scanner_catches_every_form_of_a_dbmodel_import(source: str) -> None:
    assert _source_violations(textwrap.dedent(source), ROUTER_MODULE, "qdash.dbmodel") != []


@pytest.mark.parametrize(
    "source",
    [
        "from qdash.repository import MongoUserRepository",
        "from qdash.repository.user import UserDocument",
        "from .. import services",
        "from ..services import orchestration",
        "from . import dbmodel_helpers",
        "import qdash.dbmodels_archive",
        "from qdash import *",
    ],
)
def test_scanner_allows_imports_outside_dbmodel(source: str) -> None:
    assert _source_violations(source, ROUTER_MODULE, "qdash.dbmodel") == []


def test_relative_imports_resolve_from_a_package_init() -> None:
    """In ``qdash/api/routers/__init__.py`` one dot is ``qdash.api.routers`` itself."""

    def violations(source: str) -> list[tuple[int, str]]:
        return _source_violations(source, "qdash.api.routers", "qdash.dbmodel", is_package=True)

    assert violations("from ...dbmodel import lookups") == [
        (1, "qdash.dbmodel"),
        (1, "qdash.dbmodel.lookups"),
    ]
    assert violations("from ... import dbmodel") == [(1, "qdash.dbmodel")]
    assert violations("from ..dbmodel import lookups") == []


def test_scanner_catches_relative_and_aliased_prefect_imports() -> None:
    assert (
        _source_violations(
            "from qdash.api.adapters import prefect", "qdash.api.services.example", "prefect"
        )
        == []
    )
    assert _source_violations("import prefect as pf", "qdash.api.services.example", "prefect") == [
        (1, "prefect")
    ]
    assert _source_violations(
        "from prefect.client import orchestration", "qdash.api.services.example", "prefect"
    ) == [(1, "prefect.client"), (1, "prefect.client.orchestration")]
