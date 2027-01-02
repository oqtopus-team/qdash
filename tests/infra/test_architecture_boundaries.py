"""Static architecture boundary guardrails for hand-written sources.

These tests parse source files from the repository and need no services. They keep the
layers of QDash loosely coupled: the API and the workflow engine never import each other,
shared code does not reach up into persistence or heavy libraries, and TypeScript packages
and UI primitives do not reach into code they should not depend on.

Most of them are ratchets: a per-file baseline records today's violations, and a test fails
when a file adds a violation past its baseline and when a file drops below its entry (or no
longer exists), so the entry is lowered or deleted in the same change and the ratchet stays
tight.
"""

import ast
import os
import re
import string
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
QUBEX_PLUGIN_SRC = "plugins/qdash-qubex/src/qdash_qubex"
QUBEX_EMULATOR_PLUGIN_SRC = "plugins/qdash-qubex-emulator/src/qdash_qubex_emulator"

# Generated code is rewritten by `mise run generate`; it is not held to these rules.
_GENERATED_DIRS = (
    "ui/src/client/",
    "ui/src/schemas/",
    "clients/typescript/src/generated/",
    "sdks/typescript/src/_generated/",
)
# Dependency, build, fixture and test directories never hold production sources.
_SKIPPED_DIR_NAMES = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        ".next",
        "__pycache__",
        "__tests__",
        "tests",
        "test",
        "testdata",
    }
)
_TEST_FILE_PATTERN = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
_TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts"})


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _is_production_source(path: Path) -> bool:
    """Return whether a file is hand-written, non-test source."""
    rel = _relative(path)
    if rel.startswith(_GENERATED_DIRS):
        return False
    if _SKIPPED_DIR_NAMES.intersection(path.relative_to(REPO_ROOT).parts[:-1]):
        return False
    if _TEST_FILE_PATTERN.search(path.name):
        return False
    return not path.name.startswith("test_")


def _iter_sources(roots: Iterable[str], suffixes: frozenset[str]) -> Iterator[Path]:
    """Yield production source files with the given suffixes under each root.

    A root may also name a single source file.
    """
    for root in roots:
        base = REPO_ROOT / root
        if base.is_file() and base.suffix in suffixes:
            yield base
            continue
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix in suffixes and path.is_file() and _is_production_source(path):
                yield path


def _ratchet_violations(counts: Mapping[str, int], baseline: Mapping[str, int]) -> list[str]:
    """Return a line for each file that exceeds its baseline (default zero) or drops below it.

    A file below its entry, including one that no longer exists, must have the entry lowered
    or deleted, so a removed violation cannot quietly come back.
    """
    grown = [
        f"{rel}: {count} (baseline {baseline.get(rel, 0)})"
        for rel, count in sorted(counts.items())
        if count > baseline.get(rel, 0)
    ]
    stale = [
        f"{rel}: {counts.get(rel, 0)} (baseline {allowed}; lower or delete this stale entry)"
        for rel, allowed in sorted(baseline.items())
        if counts.get(rel, 0) < allowed
    ]
    return grown + stale


def _module_name(path: Path) -> str:
    """Return the dotted module name of a file under the nearest enclosing `src/` directory."""
    relative = path.relative_to(REPO_ROOT)
    src_index = len(relative.parts) - 1 - relative.parts[::-1].index("src")
    parts = list(relative.with_suffix("").parts[src_index + 1 :])
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _import_units(source: str, package: str) -> Iterator[tuple[str, ...]]:
    """Yield, per import unit in Python source, every absolute module the unit may bind.

    `import a, b` is one unit per alias. `from a import x, y` is a single unit that yields
    `a`, `a.x` and `a.y`, because `x` may be a submodule: `from qdash import workflow` and
    `from .. import workflow` both bind `qdash.workflow`. Relative imports resolve against
    ``package``. Imports inside functions and `TYPE_CHECKING` blocks count too, because they
    still couple the two modules.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from ((alias.name,) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                parent = node.module or ""
            else:
                base = package.split(".")
                anchor = base[: len(base) - (node.level - 1)]
                parent = ".".join(anchor if node.module is None else [*anchor, node.module])
            names = (f"{parent}.{alias.name}" for alias in node.names if alias.name != "*")
            yield (parent, *names)


def _file_import_units(path: Path) -> Iterator[tuple[str, ...]]:
    """Yield the import units of a Python file under a `src/` directory."""
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    yield from _import_units(path.read_text(encoding="utf-8"), package)


def _matches(modules: Iterable[str], prefixes: Iterable[str]) -> bool:
    """Return whether any module is one of the prefixes or a submodule of one."""
    return any(
        module == prefix or module.startswith(f"{prefix}.")
        for module in modules
        for prefix in prefixes
    )


def _import_counts(roots: Iterable[str], forbidden: Iterable[str]) -> dict[str, int]:
    """Count, per Python file under each root, the import units that bind a forbidden module."""
    prefixes = tuple(forbidden)
    counts: dict[str, int] = {}
    for path in _iter_sources(roots, frozenset({".py"})):
        count = sum(_matches(unit, prefixes) for unit in _file_import_units(path))
        if count:
            counts[_relative(path)] = count
    return counts


def test_api_does_not_import_workflow() -> None:
    """`qdash.api` never imports `qdash.workflow`; they talk through Prefect and the DB."""
    violations = sorted(_import_counts(["src/qdash/api"], ["qdash.workflow"]))

    assert not violations, (
        "The API must not import the workflow engine: it would pull Prefect and qubex into "
        "the API process. Move the shared code to `qdash.common`, `qdash.datamodel` or a "
        "repository module, or trigger the workflow through its deployment:\n"
        + "\n".join(violations)
    )


def test_workflow_does_not_import_api() -> None:
    """`qdash.workflow` never imports `qdash.api`."""
    violations = sorted(_import_counts(["src/qdash/workflow"], ["qdash.api"]))

    assert not violations, (
        "The workflow engine must not import the API package. Move the shared code to "
        "`qdash.common`, `qdash.datamodel` or a repository module that both layers can "
        "import:\n" + "\n".join(violations)
    )


def test_api_and_workflow_do_not_import_the_runtime() -> None:
    """``qdash.runtime`` and ``qdash.cli`` start the API and the worker; neither depends on them."""
    violations = sorted(
        _import_counts(["src/qdash/api", "src/qdash/workflow"], ["qdash.runtime", "qdash.cli"])
    )
    assert not violations, f"qdash.runtime or qdash.cli imported from: {violations}"


def test_runtime_does_not_import_the_cli() -> None:
    """``qdash.cli`` builds on ``qdash.runtime``, never the reverse."""
    violations = sorted(_import_counts(["src/qdash/runtime"], ["qdash.cli"]))

    assert not violations, (
        "The runtime must not import the CLI. Move the shared code to `qdash.runtime`:\n"
        + "\n".join(violations)
    )


def test_agent_does_not_import_app_layers() -> None:
    """`qdash.agent` never imports the API, the workflow, the runtime, or the CLI."""
    violations = sorted(
        _import_counts(
            ["src/qdash/agent"], ["qdash.api", "qdash.workflow", "qdash.runtime", "qdash.cli"]
        )
    )

    assert not violations, (
        "The agent context must not import an application layer. Move the code that needs both "
        "to that layer, or pass in what it needs:\n" + "\n".join(violations)
    )


def test_datamodel_does_not_import_higher_layers() -> None:
    """`qdash.datamodel` never imports persistence, the API, the workflow, or the runtime."""
    violations = sorted(
        _import_counts(
            ["src/qdash/datamodel"],
            [
                "qdash.dbmodel",
                "qdash.repository",
                "qdash.api",
                "qdash.workflow",
                "qdash.runtime",
                "qdash.cli",
            ],
        )
    )

    assert not violations, (
        "The data models must not import a higher layer. Move the code that needs both to "
        "that layer:\n" + "\n".join(violations)
    )


def test_common_does_not_import_higher_layers() -> None:
    """`qdash.common` never imports the API, the workflow, the runtime, or the CLI."""
    violations = sorted(
        _import_counts(
            ["src/qdash/common"], ["qdash.api", "qdash.workflow", "qdash.runtime", "qdash.cli"]
        )
    )

    assert not violations, (
        "Shared code must not import a higher layer. Move the code that needs both to that "
        "layer, or pass in what it needs:\n" + "\n".join(violations)
    )


def test_dbmodel_does_not_import_higher_layers() -> None:
    """`qdash.dbmodel` never imports repositories, the API, the workflow, or the runtime."""
    violations = sorted(
        _import_counts(
            ["src/qdash/dbmodel"],
            ["qdash.repository", "qdash.api", "qdash.workflow", "qdash.runtime", "qdash.cli"],
        )
    )

    assert not violations, (
        "The database documents must not import a higher layer. Move queries to "
        "`qdash.repository` and other code to the layer that needs it:\n" + "\n".join(violations)
    )


def test_runtime_binaries_do_not_import_runtime_local() -> None:
    """`qdash.runtime.local` starts the programs of `qdash.runtime.binaries`, never the reverse."""
    violations = sorted(_import_counts(["src/qdash/runtime/binaries"], ["qdash.runtime.local"]))

    assert not violations, (
        "The binaries must not import the local instance. Move the shared code to "
        "`qdash.runtime`:\n" + "\n".join(violations)
    )


def test_the_service_keeps_no_internal_package() -> None:
    """`qdash.workflow.service._internal` is gone: the runtime plumbing lives in the layer it
    belongs to (`planning`, `execution`, or `service` itself), not in a hidden package."""
    assert not (SRC_ROOT / "qdash/workflow/service/_internal").exists()


def test_workflow_execution_does_not_import_the_service() -> None:
    """`qdash.workflow.execution`, its barriers included, never imports `qdash.workflow.service`.

    The service runs the execution layer; the execution layer never reaches back. What it needs
    from the service, the service supplies: a scheduled run's worker resources
    (`service/worker_factory.py`) and a barrier worker's borrowed runtime
    (`StepRuntime.worker_session_opener`, which `CalibrationRuntime` provides).
    """
    violations = sorted(
        _import_counts(["src/qdash/workflow/execution"], ["qdash.workflow.service"])
    )

    assert not violations, (
        "The execution layer must not import the service. Move what both need into "
        "`qdash.workflow.execution` (as `execution/settings.py` holds the run settings), or "
        "let the service supply it:\n" + "\n".join(violations)
    )


_WORKFLOW_CORE_FORBIDDEN = (
    "prefect",
    "dask",
    "distributed",
    "pymongo",
    "bunnet",
    "qubex",
    "qdash_qubex",
    "qdash_qubex_emulator",
    "qdash.calibration",
    "qdash.datamodel",
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.sdk",
    "qdash.workflow.backends",
    "qdash.workflow.calibtasks",
    "qdash.workflow.execution",
    "qdash.workflow.planning",
    "qdash.workflow.service",
)


def test_the_scheduler_core_stays_pure() -> None:
    """`qdash.workflow.core` imports no runtime, database, backend, or step definition.

    Filters and barriers reach it as plain `ConditionGate` values and barrier ops that
    `qdash.workflow.planning` lowers them to, never as the SDK's or the spec's step classes.
    """
    assert (SRC_ROOT / "qdash/workflow/core/conditions.py").is_file()
    violations = sorted(_import_counts(["src/qdash/workflow/core"], _WORKFLOW_CORE_FORBIDDEN))

    assert not violations, (
        "The scheduler core must not import a runtime or a step definition. Lower what it "
        "needs into a plain value in `qdash.workflow.planning`, or move the code to "
        "`qdash.workflow.execution`:\n" + "\n".join(violations)
    )


def test_workflow_backends_do_not_import_calibtasks() -> None:
    """`qdash.workflow.backends` never imports `qdash.workflow.calibtasks`.

    The engine and the calibration tasks both depend on the backend contract; a backend
    that reached into the tasks would make the layers circular.
    """
    violations = sorted(
        _import_counts(["src/qdash/workflow/backends"], ["qdash.workflow.calibtasks"])
    )

    assert not violations, (
        "Backends must not import calibration tasks. Move what both need into "
        "`qdash.workflow.backends`, `qdash.common` or `qdash.datamodel`:\n" + "\n".join(violations)
    )


def test_workflow_backends_do_not_import_the_execution_layer() -> None:
    """`qdash.workflow.backends` never imports `qdash.workflow.execution`, not even for types.

    The engine depends on the backend contract; what the backends read of an execution is a
    protocol of their own.
    """
    violations = sorted(
        _import_counts(["src/qdash/workflow/backends"], ["qdash.workflow.execution"])
    )

    assert not violations, (
        "Backends must not import the execution layer. Describe what they read with a "
        "protocol in `qdash.workflow.backends`:\n" + "\n".join(violations)
    )


def test_calibtasks_core_does_not_import_backend_task_packages() -> None:
    """The task contract imports neither `qubex` nor the backend task packages.

    `qdash.workflow.calibtasks` must import without `qubex` so a custom backend can run.
    QDash core builds in no task package: the `qubex` tasks of `qdash_qubex` and the
    `qubex_emulator` tasks of `qdash_qubex_emulator` load through their entry points.
    """
    calibtasks = REPO_ROOT / "src/qdash/workflow/calibtasks"
    counts = {
        rel: count
        for rel, count in _import_counts(
            ["src/qdash/workflow/calibtasks"],
            [
                "qubex",
                "qxcore",
                "qdash_qubex",
                "qdash_qubex_emulator",
            ],
        ).items()
        if (REPO_ROOT / rel).parent == calibtasks
    }
    violations = _ratchet_violations(counts, {})

    assert not violations, (
        "Top-level `qdash.workflow.calibtasks` modules must stay importable without qubex. "
        "Move backend-specific code into its plugin and load it through "
        "`ensure_backend_tasks_loaded`:\n" + "\n".join(violations)
    )


# Concrete backends and their task packages that workflow core code must not name. The
# engine, service and worker reach a backend through `BaseBackend` hooks, the registry
# (`backend_class`, `build_backend`) and `BaseTask`, so a custom backend runs without
# editing them. The `qdash_qubex` plugin also holds the Qubex rules shared with the API,
# so core code reaches those through the same hooks.
_CONCRETE_BACKEND_IMPORTS = (
    "qdash_qubex",
    "qdash_qubex_emulator",
)
_BACKEND_AGNOSTIC_ROOTS = (
    "src/qdash/workflow/execution",
    "src/qdash/workflow/service",
)


def test_workflow_core_does_not_import_concrete_backends() -> None:
    """The engine and service never import a concrete backend or its tasks."""
    violations = sorted(_import_counts(_BACKEND_AGNOSTIC_ROOTS, _CONCRETE_BACKEND_IMPORTS))

    assert not violations, (
        "Workflow core code must not import a concrete backend. Depend on `BaseBackend` "
        "and add a class-level hook there (resolve the class with "
        "`qdash.workflow.backends.backend_class`), or build the backend through "
        "`qdash.workflow.backends`:\n" + "\n".join(violations)
    )


# `qdash.common` must not import persistence, schemas or heavy libraries; that rule is enforced
# at zero by `test_common_layer_does_not_import_upper_layers` in test_code_quality_guardrails.py.


def test_common_does_not_import_backend_specific_code() -> None:
    """`qdash.common` imports neither `qubex` nor a backend plugin such as `qdash_qubex`.

    Shared code stays backend-agnostic: Qubex paths, params YAML persistence, MUX layout
    and unit rules live in the `qdash_qubex` plugin, which callers in the API and the
    workflow import directly or reach through `BaseBackend` hooks.
    """
    violations = sorted(
        _import_counts(["src/qdash/common"], ["qubex", "qdash_qubex", "qdash_qubex_emulator"])
    )

    assert not violations, (
        "`qdash.common` must stay backend-agnostic. Move backend-specific rules into the "
        "backend's plugin and pass what shared code needs in as an argument or through a "
        "`Protocol`:\n" + "\n".join(violations)
    )


# The modules of the qdash-qubex plugin that the API imports. They install without the
# plugin's worker extra, so they must load without `qubex`, Prefect, or the workflow.
_QUBEX_PLUGIN_API_LAYER = (
    f"{QUBEX_PLUGIN_SRC}/config",
    f"{QUBEX_PLUGIN_SRC}/manifest.py",
    f"{QUBEX_PLUGIN_SRC}/units.py",
    f"{QUBEX_PLUGIN_SRC}/__init__.py",
)


def test_qubex_plugin_api_layer_does_not_import_runtime_layers() -> None:
    """`qdash_qubex.config`, `.manifest` and `.units` import no backend runtime or QDash layer.

    The API imports them, so they must load without `qubex` or Prefect, must not couple the
    API and the workflow through themselves, and must not reach the plugin's worker-only
    `backend` and `tasks` packages.
    """
    violations = sorted(
        _import_counts(
            _QUBEX_PLUGIN_API_LAYER,
            [
                "qubex",
                "qxcore",
                "prefect",
                "qdash.api",
                "qdash.workflow",
                "qdash_qubex.backend",
                "qdash_qubex.tasks",
            ],
        )
    )

    assert not violations, (
        "`qdash_qubex.config`, `qdash_qubex.manifest` and `qdash_qubex.units` hold the "
        "pure-Python Qubex rules the API and the workflow share. Keep code that needs the "
        "qubex library or the workflow in `qdash_qubex.backend` or `qdash_qubex.tasks`:\n"
        + "\n".join(violations)
    )


def test_qubex_plugin_does_not_import_the_api() -> None:
    """The qdash-qubex plugin never imports `qdash.api`; the API reads only its manifest."""
    violations = sorted(_import_counts([QUBEX_PLUGIN_SRC], ["qdash.api"]))

    assert not violations, (
        "The Qubex plugin runs in the workflow worker, which does not install the API. "
        "Move the shared code to `qdash.common` or `qdash_qubex.config`:\n" + "\n".join(violations)
    )


# The modules of the qdash-qubex-emulator plugin that the API imports. They install without
# the simulator's dependencies, so they must load without `qubex`, Prefect, or the workflow.
_QUBEX_EMULATOR_PLUGIN_API_LAYER = (
    f"{QUBEX_EMULATOR_PLUGIN_SRC}/manifest.py",
    f"{QUBEX_EMULATOR_PLUGIN_SRC}/device.py",
    f"{QUBEX_EMULATOR_PLUGIN_SRC}/__init__.py",
)


def test_qubex_emulator_plugin_api_layer_does_not_import_runtime_layers() -> None:
    """`qdash_qubex_emulator.manifest` and `.device` import no backend runtime or QDash layer.

    The API imports them for the backend manifest and the chip setup preset, so they must load
    without `qubex` or Prefect and must not reach the plugin's worker-only `backend` and
    `tasks` packages.
    """
    violations = sorted(
        _import_counts(
            _QUBEX_EMULATOR_PLUGIN_API_LAYER,
            [
                "qubex",
                "qxcore",
                "qxsimulator",
                "prefect",
                "qdash.api",
                "qdash.workflow",
                "qdash_qubex.backend",
                "qdash_qubex.tasks",
                "qdash_qubex_emulator.backend",
                "qdash_qubex_emulator.tasks",
            ],
        )
    )

    assert not violations, (
        "`qdash_qubex_emulator.manifest` and `qdash_qubex_emulator.device` hold the pure-Python "
        "rules the API reads. Keep code that needs the simulator or the workflow in "
        "`qdash_qubex_emulator.backend` or `qdash_qubex_emulator.tasks`:\n" + "\n".join(violations)
    )


def test_qubex_emulator_plugin_does_not_import_the_api() -> None:
    """The qdash-qubex-emulator plugin never imports `qdash.api`."""
    violations = sorted(_import_counts([QUBEX_EMULATOR_PLUGIN_SRC], ["qdash.api"]))

    assert not violations, (
        "The Qubex emulator plugin runs in the workflow worker, which does not install the API. "
        "Move the shared code to `qdash.common` or `qdash_qubex_emulator.device`:\n"
        + "\n".join(violations)
    )


_PERSISTENCE_MODULES = ("qdash.dbmodel", "pymongo")
_PERSISTENCE_CHECKED_ROOTS = (
    "src/qdash/api/routers",
    "src/qdash/api/lib",
    "src/qdash/api/services",
    "src/qdash/agent",
    "src/qdash/workflow",
)
# Current counts of direct `qdash.dbmodel` / `pymongo` imports per file. None remain; query
# through `qdash.repository` instead of adding an entry.
_DIRECT_PERSISTENCE_IMPORT_BASELINE: dict[str, int] = {}


def test_direct_persistence_imports_do_not_grow() -> None:
    """Routers, services, the agent and the workflow do not add direct database imports."""
    counts = _import_counts(_PERSISTENCE_CHECKED_ROOTS, _PERSISTENCE_MODULES)
    violations = _ratchet_violations(counts, _DIRECT_PERSISTENCE_IMPORT_BASELINE)

    assert not violations, (
        "These files import `qdash.dbmodel` or `pymongo` directly. Query through a "
        "repository in `qdash.repository` (injected via its protocol) and exchange "
        "`qdash.datamodel` types instead:\n" + "\n".join(violations)
    )


_CALIBRATION_STATE_WRITERS = frozenset(
    {
        "update_calib_data",
        "delete_calib_parameter",
        "upsert_parameters",
        "compare_and_set_parameter",
        "update_qubit_parameters",
    }
)
_CALIBRATION_STATE_CHECKED_ROOTS = ("src/qdash/workflow", "src/qdash/api/services")


def _calibration_state_writer_calls(source: str) -> list[str]:
    """The names of direct calibration-state writer calls in Python source."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.attr
            if isinstance(func, ast.Attribute)
            else func.id
            if isinstance(func, ast.Name)
            else None
        )
        if name in _CALIBRATION_STATE_WRITERS:
            names.append(name)
    return names


def test_calibration_state_is_written_only_through_the_store() -> None:
    """The workflow and API services change ``qubit.data`` / ``coupling.data`` only via the store."""
    violations = [
        f"{_relative(path)}: {', '.join(names)}"
        for path in _iter_sources(_CALIBRATION_STATE_CHECKED_ROOTS, frozenset({".py"}))
        if (names := _calibration_state_writer_calls(path.read_text(encoding="utf-8")))
    ]

    assert not violations, (
        "Write calibration parameters through "
        "`qdash.repository.calibration_state.CalibrationStateStore` (`apply_parameters` / "
        "`delete_parameter`), which validates them, writes only the touched fields "
        "atomically, and records history:\n" + "\n".join(violations)
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("repo.update_calib_data(qid='0')", ["update_calib_data"]),
        ("QubitDocument.delete_calib_parameter()", ["delete_calib_parameter"]),
        ("upsert_parameters(project_id='p')", ["upsert_parameters"]),
        ("store.apply_parameters(target, {}, options)", []),
        ("update_calib_data = None", []),
    ],
)
def test_calibration_state_writer_scanner(source: str, expected: list[str]) -> None:
    """Calls of the retired writers are flagged; the store and plain names are not."""
    assert _calibration_state_writer_calls(source) == expected


# A `/` after one of these tokens starts a regex literal; anywhere else it is division.
_REGEX_PRECEDING_PUNCTUATION = frozenset("(,=:[!&|?{};+-*%~^>")
_REGEX_PRECEDING_KEYWORDS = frozenset(
    {
        "return",
        "typeof",
        "instanceof",
        "in",
        "of",
        "new",
        "delete",
        "void",
        "throw",
        "case",
        "do",
        "else",
        "yield",
        "await",
    }
)
_TS_IDENTIFIER_CHARS = frozenset(string.ascii_letters + string.digits + "_$")
# String literals become `\x00<index>\x00` placeholders in the scanned code, so a keyword
# followed by a placeholder is an import, re-export, dynamic import or require of that string.
_TS_IMPORT_SITE = re.compile(r"(?:\bfrom|\bimport(?:\s*\()?|\brequire\s*\()\s*\x00(\d+)\x00")


def _regex_allowed(code: list[str]) -> bool:
    """Return whether a `/` appended to the scanned code would start a regex literal."""
    end = len(code)
    while end and code[end - 1].isspace():
        end -= 1
    if not end:
        return True
    if code[end - 1] in _REGEX_PRECEDING_PUNCTUATION:
        return True
    start = end
    while start and code[start - 1] in _TS_IDENTIFIER_CHARS:
        start -= 1
    return "".join(code[start:end]) in _REGEX_PRECEDING_KEYWORDS


def _regex_literal_end(source: str, start: int) -> int | None:
    """Return the index after a regex literal opening at ``start``, or None if it is not one."""
    index, in_class = start + 1, False
    while index < len(source):
        char = source[index]
        if char == "\n":
            return None
        if char == "\\":
            index += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(source) and source[index] in _TS_IDENTIFIER_CHARS:
                index += 1
            return index
        index += 1
    return None


def _string_literal_end(source: str, start: int) -> int:
    """Return the index after the quoted string opening at ``start`` (or its line's end)."""
    quote, index = source[start], start + 1
    while index < len(source) and source[index] not in (quote, "\n"):
        index += 2 if source[index] == "\\" else 1
    return min(index + 1, len(source))


def _template_text_end(source: str, start: int) -> tuple[int, bool]:
    """Skip template literal text from ``start``.

    Return the index after the closing backtick or the `${` that opens an interpolation, and
    whether an interpolation was opened.
    """
    index = start
    while index < len(source):
        if source[index] == "\\":
            index += 2
        elif source[index] == "`":
            return index + 1, False
        elif source.startswith("${", index):
            return index + 2, True
        else:
            index += 1
    return index, False


def _scan_ts(source: str) -> tuple[str, list[str]]:
    """Return TS/JS code with comments, regex literals and template text removed.

    String literals are replaced by placeholders and returned in order. Code inside template
    `${...}` interpolations is kept, tracking brace depth so nested objects and templates are
    resumed correctly.
    """
    code: list[str] = []
    strings: list[str] = []
    # Brace depth inside each open template interpolation, innermost last.
    interpolations: list[int] = []
    index = 0
    while index < len(source):
        char = source[index]
        if source.startswith("//", index):
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline
            code.append(" ")
        elif source.startswith("/*", index):
            close = source.find("*/", index + 2)
            index = len(source) if close < 0 else close + 2
            code.append(" ")
        elif char in "\"'":
            end = _string_literal_end(source, index)
            strings.append(source[index + 1 : end - 1])
            code.append(f"\x00{len(strings) - 1}\x00")
            index = end
        elif char == "`" or (char == "}" and interpolations and interpolations[-1] == 0):
            if char == "}":
                interpolations.pop()
            index, opened = _template_text_end(source, index + 1)
            if opened:
                interpolations.append(0)
            code.append(" ")
        elif char == "/" and _regex_allowed(code):
            end = _regex_literal_end(source, index)
            code.append(" " if end is not None else char)
            index = end if end is not None else index + 1
        else:
            if interpolations and char in "{}":
                interpolations[-1] += 1 if char == "{" else -1
            code.append(char)
            index += 1
    return "".join(code), strings


def _ts_import_specifiers(source: str) -> list[str]:
    """Return the module specifiers a TS/JS file imports, re-exports or requires.

    A commented-out import, an import shown in a string or regex, and a member call such as
    `loader.import("x")` are not imports; a comment between `from` and its specifier and an
    `import()` inside a template interpolation are.
    """
    code, strings = _scan_ts(source)
    specifiers = []
    for match in _TS_IMPORT_SITE.finditer(code):
        position = match.start()
        while position and code[position - 1].isspace():
            position -= 1
        # `loader.import(...)`, `obj?.require(...)` and `$import(...)` are member calls.
        if not (position and code[position - 1] in ".$"):
            specifiers.append(strings[int(match.group(1))])
    return specifiers


# Each independently published or deployed TypeScript package resolves imports inside itself.
_TS_PACKAGE_ROOTS = (
    "agent-runtime",
    "packages/agent-ui-spec",
    "packages/pi-qdash",
    "packages/pi-qcaleval",
    "clients/typescript",
    "sdks/typescript",
)
# Current counts of relative imports that leave their package root. None remain; import another
# workspace package by name instead of adding an entry.
_TS_CROSS_PACKAGE_IMPORT_BASELINE: dict[str, int] = {}


def _leaves_package(specifier: str, importer_dir: Path, package_root: Path) -> bool:
    """Return whether a relative specifier resolves outside ``package_root``."""
    if not specifier.startswith(("./", "../")):
        return False
    target = Path(os.path.normpath(importer_dir / specifier))
    return not target.is_relative_to(package_root)


def _escaping_specifiers(path: Path, package_root: Path) -> list[str]:
    """Return the relative import specifiers in a file that resolve outside its package."""
    return [
        specifier
        for specifier in _ts_import_specifiers(path.read_text(encoding="utf-8"))
        if _leaves_package(specifier, path.parent, package_root)
    ]


def test_typescript_packages_do_not_grow_cross_package_imports() -> None:
    """TypeScript packages do not add relative imports that reach outside their root."""
    counts: dict[str, int] = {}
    for root in _TS_PACKAGE_ROOTS:
        for path in _iter_sources([root], _TS_SUFFIXES):
            escaping = _escaping_specifiers(path, REPO_ROOT / root)
            if escaping:
                counts[_relative(path)] = len(escaping)
    violations = _ratchet_violations(counts, _TS_CROSS_PACKAGE_IMPORT_BASELINE)

    assert not violations, (
        "A relative `../` import that leaves the package root breaks the package when it is "
        "published or built alone. Depend on the other package by name in `package.json` "
        "(for example `@oqtopus-team/qdash-client`) or move the shared code into the "
        "package:\n" + "\n".join(violations)
    )


_UI_LOW_LEVEL_ROOTS = ("ui/src/components/ui", "ui/src/components/charts")
# Feature UI lives in `features/` (#2237). The legacy `components/features/` prefix still
# counts so a reintroduced directory cannot bypass this ratchet.
_UI_FEATURE_PREFIXES = ("@/components/features/", "@/features/")
# Current counts of feature imports in primitives and charts. Lower an entry when you move
# the dependency out and delete it at zero; never raise one.
_UI_FEATURE_IMPORT_BASELINE: dict[str, int] = {}


def test_ui_primitives_and_charts_do_not_grow_feature_imports() -> None:
    """UI primitives and charts do not add imports from feature UI."""
    counts: dict[str, int] = {}
    for path in _iter_sources(_UI_LOW_LEVEL_ROOTS, frozenset({".ts", ".tsx"})):
        specifiers = _ts_import_specifiers(path.read_text(encoding="utf-8"))
        count = sum(specifier.startswith(_UI_FEATURE_PREFIXES) for specifier in specifiers)
        if count:
            counts[_relative(path)] = count
    violations = _ratchet_violations(counts, _UI_FEATURE_IMPORT_BASELINE)

    assert not violations, (
        "Reusable primitives in `components/ui/` and charts in `components/charts/` must not "
        "depend on feature UI. Move the shared piece down into `components/ui/` or "
        "`components/charts/`, or let the feature pass it in as a prop or render slot:\n"
        + "\n".join(violations)
    )


@pytest.mark.parametrize(
    ("source", "package", "forbidden"),
    [
        ("from qdash import workflow", "qdash.api.routers", "qdash.workflow"),
        ("from .. import workflow", "qdash.api", "qdash.workflow"),
        ("from ... import workflow", "qdash.api.routers", "qdash.workflow"),
        ("from qdash import dbmodel", "qdash.api.services", "qdash.dbmodel"),
        (
            "from qdash.dbmodel.hardware.chip import ChipDocument",
            "qdash.api.services",
            "qdash.dbmodel",
        ),
        ("import pymongo.errors", "qdash.agent", "pymongo"),
        ("def f() -> None:\n    from qdash import api\n", "qdash.workflow", "qdash.api"),
    ],
)
def test_python_import_scanner_flags_forbidden_imports(
    source: str, package: str, forbidden: str
) -> None:
    """Each import form that binds a forbidden module counts as exactly one import."""
    units = list(_import_units(source, package))

    assert sum(_matches(unit, [forbidden]) for unit in units) == 1


@pytest.mark.parametrize(
    ("source", "package"),
    [
        ("from qdash import common, repository", "qdash.api"),
        ("from qdash.common import workflow_helpers", "qdash.api"),
        ("from . import workflow", "qdash.api.routers"),
        ("from qdash.workflows import x", "qdash.api"),
    ],
)
def test_python_import_scanner_ignores_allowed_imports(source: str, package: str) -> None:
    """Sibling modules and look-alike names are not mistaken for `qdash.workflow`."""
    units = _import_units(source, package)

    assert not any(_matches(unit, ["qdash.workflow"]) for unit in units)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('import { a } from "../x";', ["../x"]),
        ("import type * as T from '../x';", ["../x"]),
        ('export * from "../x";', ["../x"]),
        ('import "../x";', ["../x"]),
        ('const m = await import("../x");', ["../x"]),
        ('const m = require("../x");', ["../x"]),
        ('import x from /* reason */ "../x";', ["../x"]),
        ('const m = import(/* webpackChunkName: "x" */ "../x");', ["../x"]),
        ('import {\n  a, // why\n  b,\n} from "../x";', ["../x"]),
        ('// import { a } from "../x";', []),
        ('/*\nimport { a } from "../x";\n*/', []),
        ('const doc = `import { a } from "../x";`;', []),
        ("const doc = 'import { a } from \"../x\"';", []),
        ('const url = "https://example.com"; import "../x";', ["../x"]),
        ('const path = "@/components/features/chat/CodeBlock";', []),
        ('const items = Array.from("../x");', []),
        ('const m = loader.import("../x");', []),
        ('const m = obj?.require("../x");', []),
        ('const m = obj\n  .import("../x");', []),
        ('const re = /"/; import x from "../x";', ["../x"]),
        ("const re = /[/']/g; import x from '../x';", ["../x"]),
        ('const half = a / 2; import x from "../x";', ["../x"]),
        ('const message = `${await import("../x")}`;', ["../x"]),
        ('const t = `a ${f({ k: `b ${require("../x")}` })} c`; import "../y";', ["../x", "../y"]),
        ('const t = `${"a"}`; // import "../x"', []),
    ],
)
def test_typescript_import_scanner_reads_only_import_specifiers(
    source: str, expected: list[str]
) -> None:
    """Only real import, re-export, dynamic import and require specifiers are returned."""
    assert _ts_import_specifiers(source) == expected


def test_typescript_package_escape_resolves_relative_to_the_importer() -> None:
    """A relative specifier escapes only when it resolves outside the package root."""
    root = REPO_ROOT / "agent-runtime"
    importer_dir = root / "src/tools"

    assert _leaves_package("../../../packages/pi-qdash/extensions/qdash.ts", importer_dir, root)
    assert not _leaves_package("../../package.json", importer_dir, root)
    assert not _leaves_package("@oqtopus-team/qdash-client", importer_dir, root)


@pytest.mark.parametrize(
    ("source", "count"),
    [
        ('import { CodeBlock } from "@/components/features/chat/CodeBlock";', 1),
        ('import { CodeBlock } from "@/features/chat/CodeBlock";', 1),
        ('const m = import("@/features/chat/ChatPlotlyChart");', 1),
        ('import { Card } from "@/components/ui/Card";', 0),
        ('import { useFeatureFlag } from "@/hooks/features";', 0),
        ('const path = "@/features/chat/CodeBlock";', 0),
    ],
)
def test_ui_feature_import_prefixes(source: str, count: int) -> None:
    """Both the promoted and the legacy feature directories count as feature imports."""
    specifiers = _ts_import_specifiers(source)

    assert sum(specifier.startswith(_UI_FEATURE_PREFIXES) for specifier in specifiers) == count
