"""Static code-quality guardrails for hand-written sources.

These tests read source files from the repository and need no services. Two of them are
ratchets: a per-file baseline records today's debt, and a test fails only when a file grows
past its baseline. Shrinking, splitting or deleting a baselined file never fails; lower or
remove its entry in the same change so the ratchet stays tight.
"""

import ast
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Generated code is rewritten by `task generate`; it is not held to these rules.
_GENERATED_DIRS = (
    "ui/src/client/",
    "ui/src/schemas/",
    "clients/typescript/src/generated/",
    "sdks/typescript/src/_generated/",
    "sdks/python/src/qdash/sdk/_generated/",
)
# Dependency, build and test directories never hold production sources.
_SKIPPED_DIR_NAMES = frozenset(
    {"node_modules", "dist", "build", ".next", "__pycache__", "__tests__", "tests"}
)
_TEST_FILE_PATTERN = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")

_LIGHT_ONLY_BG_50 = re.compile(
    r"\bbg-(slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal"
    r"|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-50\b"
)
# global-error.tsx replaces the root layout and renders its own <html> without a DaisyUI
# theme, so its palette is light-only by design.
_BG_50_ALLOWED_FILES = frozenset({"ui/src/app/global-error.tsx"})

# Current `as unknown as` counts. Lower an entry when you remove casts; never raise one.
_AS_UNKNOWN_AS_BASELINE: dict[str, int] = {
    "packages/pi-qdash/extensions/lib/qcal/qcal-hydration-hook.ts": 1,
    "packages/pi-qdash/extensions/lib/connection/qdash-connection-core.ts": 2,
    "packages/pi-qdash/extensions/lib/policy/tool-selection.ts": 1,
    "packages/pi-qdash/extensions/tools/task-knowledge.ts": 1,
    "sdks/typescript/src/calibration.ts": 4,
    "sdks/typescript/src/evidence.ts": 1,
    "sdks/typescript/src/results.ts": 1,
    "sdks/typescript/src/summary.ts": 2,
    "ui/src/components/charts/Plot.tsx": 1,
    "ui/src/components/features/chat/ChatUiBlock.tsx": 1,
    "ui/src/components/features/config/FilesBulkDownloadButton.tsx": 1,
    "ui/src/components/features/cryo/WiringBlockEditor.tsx": 1,
    "ui/src/components/features/forum/ForumBlockEditor.tsx": 2,
    "ui/src/components/features/metric-scripts/MetricScriptEditorPageContent.tsx": 2,
    "ui/src/components/features/metric-scripts/render/SeriesChart.tsx": 1,
    "ui/src/contexts/agentChat/wire.ts": 1,
    "ui/src/hooks/useMetricsConfig.ts": 1,
    "ui/src/lib/agentUiSpec.ts": 1,
    "ui/src/lib/blocknote/codeBlockLanguage.ts": 1,
    "ui/src/lib/fileWorkspace.ts": 1,
    "ui/src/lib/forum/exportThreadZip.ts": 2,
    "ui/src/lib/transformStep.ts": 1,
}

_DEFAULT_LINE_LIMIT = 1000
# Current line counts of files over the default limit. Lower an entry when a file shrinks
# and delete it once the file is at or under the default; never raise one.
_FILE_LINE_LIMIT_BASELINE: dict[str, int] = {}

_BROAD_EXCEPTION_NAMES = frozenset({"Exception", "BaseException"})

# macOS Finder drops .DS_Store into directories it opens; it is not a skill entry.
_IGNORED_SKILL_ENTRIES = frozenset({".DS_Store"})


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


def test_no_light_only_tailwind_bg_50_in_ui() -> None:
    """UI sources do not use palette `bg-*-50` backgrounds that vanish on dark themes."""
    violations = [
        f"{_relative(path)}:{line_number}: {match.group(0)}"
        for path in _iter_sources(["ui/src"], frozenset({".ts", ".tsx"}))
        if _relative(path) not in _BG_50_ALLOWED_FILES
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for match in _LIGHT_ONLY_BG_50.finditer(line)
    ]

    assert not violations, (
        "Palette bg-*-50 backgrounds are near-white and break contrast on dark DaisyUI "
        "themes. Use a DaisyUI semantic color (bg-base-200, bg-info/10, ...) or a tinted "
        "500 shade such as `bg-blue-500/15 text-base-content`:\n" + "\n".join(violations)
    )


def test_as_unknown_as_casts_do_not_grow() -> None:
    """Hand-written TypeScript does not add `as unknown as` double casts."""
    roots = ["ui/src", "packages", "sdks/typescript/src"]
    violations = []
    for path in _iter_sources(roots, frozenset({".ts", ".tsx"})):
        rel = _relative(path)
        count = path.read_text(encoding="utf-8").count("as unknown as")
        allowed = _AS_UNKNOWN_AS_BASELINE.get(rel, 0)
        if count > allowed:
            violations.append(f"{rel}: {count} casts (baseline {allowed})")

    assert not violations, (
        "`as unknown as` bypasses the type checker. Narrow the value with a type guard, "
        "fix the source type, or validate it at the boundary instead:\n" + "\n".join(violations)
    )


def test_production_source_file_line_limits() -> None:
    """Production modules stay under the line limit or their recorded baseline."""
    roots = ["src", "ui/src", "packages", "sdks/typescript/src", "agent-runtime/src"]
    violations = []
    for path in _iter_sources(roots, frozenset({".py", ".ts", ".tsx"})):
        rel = _relative(path)
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        limit = _FILE_LINE_LIMIT_BASELINE.get(rel, _DEFAULT_LINE_LIMIT)
        if line_count > limit:
            violations.append(f"{rel}: {line_count} lines (limit {limit})")

    assert not violations, (
        "These modules grew past their line limit. Split the module by responsibility "
        "into focused modules instead of growing a monolith:\n" + "\n".join(violations)
    )


def test_claude_skills_match_agent_skills() -> None:
    """Every shared skill in `.agents/skills/` is linked once into `.claude/skills/`."""
    agent_skills = REPO_ROOT / ".agents/skills"
    claude_skills = REPO_ROOT / ".claude/skills"
    expected = {
        path.name: path.resolve()
        for path in agent_skills.iterdir()
        if path.is_dir() and (path / "SKILL.md").is_file()
    }
    entries = sorted(p for p in claude_skills.iterdir() if p.name not in _IGNORED_SKILL_ENTRIES)
    problems = []
    for entry in entries:
        target = expected.get(entry.name)
        if not entry.is_symlink():
            problems.append(f"{entry.name}: not a symlink")
        elif target is None:
            problems.append(f"{entry.name}: no matching skill in .agents/skills/")
        elif entry.resolve() != target:
            problems.append(f"{entry.name}: resolves to {entry.resolve()}, expected {target}")
    linked = {entry.name for entry in entries}
    problems.extend(f"{name}: missing link" for name in sorted(expected.keys() - linked))

    assert not problems, (
        "Claude Code loads skills from `.claude/skills/`. Link each skill with "
        "`ln -s ../../.agents/skills/<name> .claude/skills/<name>`:\n" + "\n".join(problems)
    )


def _exception_name(node: ast.expr) -> str | None:
    """Return the bare class name of a `Name` or `Attribute` exception expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


# `AppError` subclasses from `qdash.common.errors` (re-exported by `qdash.api.lib.errors`),
# which services raise instead of HTTPException.
_APP_ERROR_NAMES = frozenset(
    {
        "AppError",
        "ValidationError",
        "AuthenticationError",
        "PermissionDeniedError",
        "NotFoundError",
        "ConflictError",
        "PayloadTooLargeError",
        "ExternalDependencyError",
        "OperationFailedError",
    }
)


def _raised_http_errors(body: list[ast.stmt]) -> set[str]:
    """Return the HTTP error classes a try body raises outside nested try blocks and scopes."""
    raised: set[str] = set()
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(
            node,
            ast.Try | ast.TryStar | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        ):
            continue
        if isinstance(node, ast.Raise) and node.exc is not None:
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            name = _exception_name(exc)
            if name == "HTTPException" or name in _APP_ERROR_NAMES:
                raised.add(name)
        stack.extend(ast.iter_child_nodes(node))
    return raised


def _catches(handler_names: set[str], raised: str) -> bool:
    """Return whether a handler catching ``handler_names`` passes ``raised`` through."""
    if raised == "HTTPException":
        return "HTTPException" in handler_names
    return raised in handler_names or "AppError" in handler_names


def _handler_names(handler: ast.ExceptHandler) -> set[str]:
    """Return the class names a handler catches; a bare `except:` yields BaseException."""
    if handler.type is None:
        return {"BaseException"}
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {name for name in map(_exception_name, types) if name is not None}


def test_api_services_do_not_swallow_http_exception() -> None:
    """A broad handler does not catch an HTTPException or AppError raised in its try body."""
    services = REPO_ROOT / "src/qdash/api/services"
    paths = sorted(services.rglob("*.py"))
    violations = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try | ast.TryStar):
                continue
            pending = _raised_http_errors(node.body)
            for handler in node.handlers:
                if not pending:
                    break
                names = _handler_names(handler)
                pending = {raised for raised in pending if not _catches(names, raised)}
                if pending and names & _BROAD_EXCEPTION_NAMES:
                    violations.append(f"{_relative(path)}:{handler.lineno}")
                    break

    assert not violations, (
        "A broad `except Exception` catches the HTTPException or AppError raised in its try "
        "body and replaces the intended status code. Add `except HTTPException: raise` or "
        "`except AppError: raise` before the broad handler:\n" + "\n".join(violations)
    )


# `qdash.common` is the bottom layer shared by the API and the workflow worker. It must not
# reach into persistence, the datamodel, or a runtime-only dependency (Qubex runs only in the
# worker, Plotly only in the API), so neither service has to install the other's stack.
_COMMON_FORBIDDEN_IMPORTS = (
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.datamodel",
    "qubex",
    "plotly",
)


def _module_package(path: Path) -> str:
    """Dotted package a file under ``src/`` resolves its relative imports against."""
    parts = path.relative_to(REPO_ROOT / "src").with_suffix("").parts
    return ".".join(parts[:-1])


def _imported_modules(tree: ast.AST, package: str) -> Iterator[tuple[int, str]]:
    """Yield every absolute module an import names, with relative imports resolved.

    ``from X import name`` yields both ``X`` and ``X.name`` so that importing a
    subpackage by name (``from qdash import dbmodel``) is checked like a module.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                package_parts = package.split(".")
                anchor = package_parts[: len(package_parts) - (node.level - 1)]
                base = ".".join([*anchor, *([node.module] if node.module is not None else [])])
            yield node.lineno, base
            for alias in node.names:
                if alias.name != "*":
                    yield node.lineno, f"{base}.{alias.name}"


def _forbidden_common_imports(source: str, package: str) -> list[tuple[int, str]]:
    return [
        (line, module)
        for line, module in _imported_modules(ast.parse(source), package)
        if any(
            module == forbidden or module.startswith(f"{forbidden}.")
            for forbidden in _COMMON_FORBIDDEN_IMPORTS
        )
    ]


def test_common_layer_does_not_import_upper_layers() -> None:
    """`qdash.common` imports, lazy and type-only ones included, stay below its consumers."""
    common = REPO_ROOT / "src/qdash/common"
    violations = [
        f"{_relative(path)}:{line}: {module}"
        for path in sorted(common.rglob("*.py"))
        for line, module in _forbidden_common_imports(
            path.read_text(encoding="utf-8"), _module_package(path)
        )
    ]

    assert not violations, (
        "qdash.common must stay importable without the database, datamodel, Qubex or Plotly. "
        "Move the code to the layer that owns the dependency (repository, workflow or api) "
        "or pass the data in:\n" + "\n".join(violations)
    )


def test_common_layer_guard_resolves_package_and_relative_imports() -> None:
    package = _module_package(REPO_ROOT / "src/qdash/common/config/loader.py")

    assert package == "qdash.common.config"
    assert _forbidden_common_imports("from qdash import dbmodel\n", package) == [
        (1, "qdash.dbmodel")
    ]
    assert _forbidden_common_imports(
        "from ...repository import MongoChipRepository\n", package
    ) == [(1, "qdash.repository"), (1, "qdash.repository.MongoChipRepository")]
    assert _forbidden_common_imports(
        "from ..repository import MongoChipRepository\n",
        _module_package(REPO_ROOT / "src/qdash/common/mux_mapping.py"),
    ) == [(1, "qdash.repository"), (1, "qdash.repository.MongoChipRepository")]
    assert _forbidden_common_imports("from . import foo\nfrom .. import units\n", package) == []
