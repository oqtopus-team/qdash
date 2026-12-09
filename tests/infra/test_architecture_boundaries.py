"""Static architecture boundary guardrails for hand-written sources.

These tests parse source files from the repository and need no services. They keep the
layers of QDash loosely coupled: the API and the workflow engine never import each other,
shared code does not reach up into persistence or heavy libraries, and TypeScript packages
and UI primitives do not reach into code they should not depend on.

Most of them are ratchets: a per-file baseline records today's violations, and a test fails
only when a file adds a violation past its baseline. Removing a violation never fails; lower
or delete the file's entry in the same change so the ratchet stays tight.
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

# Generated code is rewritten by `task generate`; it is not held to these rules.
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
    """Yield production source files with the given suffixes under each root."""
    for root in roots:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.suffix in suffixes and path.is_file() and _is_production_source(path):
                yield path


def _ratchet_violations(counts: Mapping[str, int], baseline: Mapping[str, int]) -> list[str]:
    """Return a line for each file whose count exceeds its baseline (default zero)."""
    return [
        f"{rel}: {count} (baseline {baseline.get(rel, 0)})"
        for rel, count in sorted(counts.items())
        if count > baseline.get(rel, 0)
    ]


def _module_name(path: Path) -> str:
    """Return the dotted module name of a file under `src/`."""
    parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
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
    """Yield the import units of a Python file under `src/`."""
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


# Concrete backends the engine may name. Lower an entry when you remove an import and
# delete it at zero; never raise one.
_ENGINE_CONCRETE_BACKEND_IMPORTS = (
    "qdash.workflow.backends.qubex",
    "qdash.workflow.backends.fake",
)
_ENGINE_CONCRETE_BACKEND_BASELINE: dict[str, int] = {
    "src/qdash/workflow/engine/scheduler/wiring.py": 1,
}


def test_engine_does_not_grow_concrete_backend_imports() -> None:
    """The engine reaches backends through `BaseBackend` and the registry, not by class."""
    counts = _import_counts(["src/qdash/workflow/engine"], _ENGINE_CONCRETE_BACKEND_IMPORTS)
    violations = _ratchet_violations(counts, _ENGINE_CONCRETE_BACKEND_BASELINE)

    assert not violations, (
        "The workflow engine must not import a concrete backend. Depend on `BaseBackend` "
        "and add a hook there, or build the backend through `qdash.workflow.backends`:\n"
        + "\n".join(violations)
    )


# `qdash.common` is the bottom layer; persistence, schemas and heavy libraries sit above it.
_COMMON_FORBIDDEN_IMPORTS = (
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.datamodel",
    "qubex",
    "plotly",
)
# Current counts of forbidden imports per file. Lower an entry when you remove an import
# and delete it at zero; never raise one.
_COMMON_UPWARD_IMPORT_BASELINE: dict[str, int] = {
    "src/qdash/common/config/params_updater.py": 1,
    "src/qdash/common/domain/qubit.py": 1,
    "src/qdash/common/mux_mapping.py": 1,
    "src/qdash/common/raw_data.py": 1,
    "src/qdash/common/visualization/metrics_chart.py": 1,
}


def test_common_does_not_grow_upward_imports() -> None:
    """`qdash.common` does not add imports of persistence, schema or heavy libraries."""
    counts = _import_counts(["src/qdash/common"], _COMMON_FORBIDDEN_IMPORTS)
    violations = _ratchet_violations(counts, _COMMON_UPWARD_IMPORT_BASELINE)

    assert not violations, (
        "`qdash.common` must stay importable without the database models, repositories, "
        "datamodel schemas, qubex or plotly. Move the code that needs them up into the "
        "layer that uses it, or pass the data in through a plain type or `Protocol`:\n"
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
# Current counts of direct `qdash.dbmodel` / `pymongo` imports per file. Lower an entry when
# a file moves its queries into `qdash.repository` and delete it at zero; never raise one.
_DIRECT_PERSISTENCE_IMPORT_BASELINE: dict[str, int] = {
    "src/qdash/agent/services/data_access.py": 23,
    "src/qdash/api/services/admin_execution_lock_service.py": 4,
    "src/qdash/api/services/admin_service.py": 4,
    "src/qdash/api/services/agent_apply_reconciliation.py": 2,
    "src/qdash/api/services/agent_candidate_commit.py": 5,
    "src/qdash/api/services/agent_chat/branching.py": 2,
    "src/qdash/api/services/agent_chat/merge.py": 1,
    "src/qdash/api/services/agent_chat/removal.py": 1,
    "src/qdash/api/services/agent_chat/runtime_target.py": 1,
    "src/qdash/api/services/agent_chat/serialization.py": 1,
    "src/qdash/api/services/agent_chat/service.py": 2,
    "src/qdash/api/services/agent_chat/store.py": 4,
    "src/qdash/api/services/agent_chat/turns.py": 1,
    "src/qdash/api/services/agent_chat_share_service.py": 5,
    "src/qdash/api/services/agent_execution_links.py": 2,
    "src/qdash/api/services/agent_intervention/documents.py": 2,
    "src/qdash/api/services/agent_intervention/forum.py": 7,
    "src/qdash/api/services/agent_intervention/notifications.py": 3,
    "src/qdash/api/services/agent_intervention/plan.py": 2,
    "src/qdash/api/services/agent_intervention/records.py": 2,
    "src/qdash/api/services/agent_intervention/responses.py": 1,
    "src/qdash/api/services/agent_intervention/service.py": 4,
    "src/qdash/api/services/agent_intervention/settlement.py": 2,
    "src/qdash/api/services/agent_intervention/slack.py": 1,
    "src/qdash/api/services/agent_intervention/validation.py": 6,
    "src/qdash/api/services/agent_parameter_update/apply.py": 1,
    "src/qdash/api/services/agent_parameter_update/authority.py": 4,
    "src/qdash/api/services/agent_parameter_update/commit.py": 3,
    "src/qdash/api/services/agent_parameter_update/evaluations.py": 1,
    "src/qdash/api/services/agent_parameter_update/evidence.py": 2,
    "src/qdash/api/services/agent_parameter_update/guards.py": 2,
    "src/qdash/api/services/agent_session/actions.py": 3,
    "src/qdash/api/services/agent_session/audit.py": 3,
    "src/qdash/api/services/agent_session/audit_commit_events.py": 1,
    "src/qdash/api/services/agent_session/audit_events.py": 1,
    "src/qdash/api/services/agent_session/audit_records.py": 6,
    "src/qdash/api/services/agent_session/backend_apply.py": 3,
    "src/qdash/api/services/agent_session/candidates.py": 4,
    "src/qdash/api/services/agent_session/dispatch.py": 3,
    "src/qdash/api/services/agent_session/lifecycle.py": 5,
    "src/qdash/api/services/agent_session/mappers.py": 1,
    "src/qdash/api/services/agent_session/proposals.py": 2,
    "src/qdash/api/services/agent_session/records.py": 5,
    "src/qdash/api/services/agent_session/service.py": 2,
    "src/qdash/api/services/agent_session_gate.py": 4,
    "src/qdash/api/services/agent_session_graph.py": 5,
    "src/qdash/api/services/agent_session_group_summary.py": 1,
    "src/qdash/api/services/agent_session_notifications.py": 3,
    "src/qdash/api/services/audit_timeline.py": 2,
    "src/qdash/api/services/auth_service.py": 1,
    "src/qdash/api/services/calibration_audit_decisions.py": 1,
    "src/qdash/api/services/calibration_audit_events.py": 1,
    "src/qdash/api/services/calibration_audit_evidence.py": 2,
    "src/qdash/api/services/calibration_audit_records.py": 5,
    "src/qdash/api/services/calibration_audit_search.py": 1,
    "src/qdash/api/services/calibration_github_service.py": 1,
    "src/qdash/api/services/calibration_pipeline_plan_service.py": 2,
    "src/qdash/api/services/calibration_pipeline_service.py": 3,
    "src/qdash/api/services/calibration_run_state.py": 1,
    "src/qdash/api/services/calibration_session_audit.py": 3,
    "src/qdash/api/services/calibration_session_groups.py": 2,
    "src/qdash/api/services/calibration_session_lifecycle.py": 4,
    "src/qdash/api/services/calibration_session_links.py": 4,
    "src/qdash/api/services/calibration_session_service.py": 5,
    "src/qdash/api/services/chat_transcript.py": 1,
    "src/qdash/api/services/chat_turn_runs.py": 1,
    "src/qdash/api/services/chip/initializer.py": 5,
    "src/qdash/api/services/chip/service.py": 8,
    "src/qdash/api/services/cooldown_service.py": 2,
    "src/qdash/api/services/cooldown_wiring_event_service.py": 2,
    "src/qdash/api/services/cryostat_service.py": 1,
    "src/qdash/api/services/dashboard_service.py": 2,
    "src/qdash/api/services/evaluation/assets.py": 2,
    "src/qdash/api/services/evaluation/chat_recorder.py": 4,
    "src/qdash/api/services/evaluation/lifecycle.py": 2,
    "src/qdash/api/services/evaluation/models.py": 2,
    "src/qdash/api/services/evaluation/selection.py": 4,
    "src/qdash/api/services/evaluation/serialization.py": 2,
    "src/qdash/api/services/evaluation/service.py": 3,
    "src/qdash/api/services/execution/progress.py": 1,
    "src/qdash/api/services/execution/reconciliation.py": 1,
    "src/qdash/api/services/execution/responses.py": 3,
    "src/qdash/api/services/execution/service.py": 1,
    "src/qdash/api/services/execution_group_list.py": 2,
    "src/qdash/api/services/execution_group_rows.py": 3,
    "src/qdash/api/services/execution_reconciliation.py": 1,
    "src/qdash/api/services/execution_triage_report.py": 2,
    "src/qdash/api/services/execution_triage_service.py": 4,
    "src/qdash/api/services/flow/library.py": 2,
    "src/qdash/api/services/flow_schedule_service.py": 1,
    "src/qdash/api/services/forum/ai_reply.py": 1,
    "src/qdash/api/services/forum/normalization.py": 3,
    "src/qdash/api/services/forum/notifications.py": 1,
    "src/qdash/api/services/forum/numbering.py": 3,
    "src/qdash/api/services/forum/queries.py": 1,
    "src/qdash/api/services/forum/responses.py": 3,
    "src/qdash/api/services/forum/service.py": 2,
    "src/qdash/api/services/forum/taxonomy.py": 3,
    "src/qdash/api/services/manual_update_service.py": 5,
    "src/qdash/api/services/metric_script_service.py": 1,
    "src/qdash/api/services/metrics_service.py": 2,
    "src/qdash/api/services/note/comments.py": 1,
    "src/qdash/api/services/note/events.py": 1,
    "src/qdash/api/services/note/scope.py": 5,
    "src/qdash/api/services/note/service.py": 3,
    "src/qdash/api/services/note/summary.py": 5,
    "src/qdash/api/services/note/targets.py": 4,
    "src/qdash/api/services/notification_service.py": 5,
    "src/qdash/api/services/pi_chat/payload.py": 1,
    "src/qdash/api/services/pi_chat/runtime.py": 2,
    "src/qdash/api/services/pipeline_launch.py": 2,
    "src/qdash/api/services/project_service.py": 3,
    "src/qdash/api/services/provenance/serialization.py": 1,
    "src/qdash/api/services/provenance/service.py": 1,
    "src/qdash/api/services/provenance/trends.py": 1,
    "src/qdash/api/services/reanalysis/service.py": 1,
    "src/qdash/api/services/reanalysis/source_loader.py": 2,
    "src/qdash/api/services/run_ledger/dispatch_state.py": 2,
    "src/qdash/api/services/run_ledger/ledger.py": 3,
    "src/qdash/api/services/run_triage_chat.py": 2,
    "src/qdash/api/services/run_triage_prompt.py": 1,
    "src/qdash/api/services/run_triage_service.py": 7,
    "src/qdash/api/services/seed_import_service.py": 2,
    "src/qdash/api/services/slack_notification_service.py": 2,
    "src/qdash/api/services/task_result_service.py": 4,
    "src/qdash/api/services/task_service.py": 2,
    "src/qdash/workflow/engine/execution/record.py": 1,
    "src/qdash/workflow/engine/task/provenance_recorder.py": 3,
    "src/qdash/workflow/engine/task/snapshot_loader.py": 2,
    "src/qdash/workflow/engine/task_runner.py": 1,
    "src/qdash/workflow/service/_internal/lifecycle.py": 2,
    "src/qdash/workflow/service/_internal/runtime/publication.py": 2,
    "src/qdash/workflow/service/agent_candidate_apply_flow.py": 3,
    "src/qdash/workflow/worker/flows/push_props/create_props.py": 1,
}


def test_direct_persistence_imports_do_not_grow() -> None:
    """Routers, services, the agent and the workflow do not add direct database imports."""
    counts = _import_counts(_PERSISTENCE_CHECKED_ROOTS, _PERSISTENCE_MODULES)
    violations = _ratchet_violations(counts, _DIRECT_PERSISTENCE_IMPORT_BASELINE)

    assert not violations, (
        "These files import `qdash.dbmodel` or `pymongo` directly. Query through a "
        "repository in `qdash.repository` (injected via its protocol) and exchange "
        "`qdash.datamodel` types instead:\n" + "\n".join(violations)
    )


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
        ("from qdash.dbmodel.chip import ChipDocument", "qdash.api.services", "qdash.dbmodel"),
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
