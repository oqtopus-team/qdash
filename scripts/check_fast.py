#!/usr/bin/env python3
"""Plan local checks for the current branch.

The changed files are the branch's commits since its merge base with ``--base``, plus staged,
unstaged, and untracked (non-ignored) files. A deleted file still picks the checks of its area,
but only existing files are passed to tools. Each kind of file gets only the checks it can
affect: Ruff, ty, and the matching pytest files for Python; typecheck, lint,
format, and related Vitest tests for ui/; the package task for a TypeScript package; and
hadolint for Dockerfiles.
With --push, check entire affected suites and scan for leaks, or run the full gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE = "origin/develop"
# Runs the named tasks from the repository root, the cwd of every step that uses it.
CI = "./scripts/ci.sh"
QUBEX = {"qdash-qubex", "qdash-qubex-emulator"}
WORKSPACE_PLUGINS = QUBEX | {"qdash-slack"}
# Backend CI runs these outside the uv workspace, each with its own pytest configuration.
OFFLINE_PLUGINS = {
    "qdash-qibocal-emulator",
    "qdash-tergite-emulator",
    "qdash-qm",
    "qdash-laboneq",
    "qdash-qblox",
}
# The paths ci-typecheck in scripts/ci.sh passes to ty; test_check_fast keeps them in step.
TYPECHECK_ROOTS = (
    "src/qdash/common",
    "src/qdash/datamodel",
    "src/qdash/dbmodel",
    "src/qdash/repository",
    "src/qdash/runtime",
    "src/qdash/cli",
    "src/qdash/api",
    "src/qdash/workflow",
    "clients/python/src/qdash/client",
    "sdks/python/src/qdash/sdk",
    "sdks/python/src/qdash/calibration",
    "sdks/plugin-python/src/qdash/plugin_sdk",
    "clients/python/tests",
    "sdks/python/tests",
    "sdks/plugin-python/tests",
    "tests",
)
PYTEST_FLAGS = ("-q", "-p", "no:cov", "-p", "no:typeguard", "--tb=short")
# Up to this many test files run in one process; more start xdist workers, which take about
# 5 s to start but share the work.
XDIST_THRESHOLD = 3
# Source mapped to tests: (source prefix, test directories to look in).
TEST_LOCATIONS = (
    ("src/qdash/", ("tests/qdash/", "tests/")),
    ("scripts/", ("tests/scripts/",)),
    ("clients/python/src/qdash/client/", ("clients/python/tests/",)),
    ("sdks/python/src/qdash/sdk/", ("sdks/python/tests/",)),
    ("sdks/python/src/qdash/calibration/", ("sdks/python/tests/",)),
    ("sdks/plugin-python/src/qdash/plugin_sdk/", ("sdks/plugin-python/tests/",)),
    ("plugins/qdash-qubex/src/qdash_qubex/", ("plugins/qdash-qubex/tests/",)),
    (
        "plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/",
        ("plugins/qdash-qubex-emulator/tests/",),
    ),
)
# Changing one of these files runs the package's own checks.
PACKAGE_TASKS = (
    ("clients/typescript/", ("build-client-ts", "test-client-ts")),
    ("sdks/typescript/", ("check-sdk-ts-package",)),
    ("packages/pi-qdash/", ("ci-pi-packages",)),
    ("packages/pi-qcaleval/", ("ci-pi-packages",)),
    ("agent-runtime/", ("ci-agent-runtime",)),
)
# The TypeScript packages that the root vite.config.ts lints and formats, and the config itself.
TS_LINT_PREFIXES = ("agent-runtime/", "clients/typescript/", "sdks/typescript/", "packages/")
TS_LINT_CONFIG = "vite.config.ts"
# hadolint reads this repository-wide policy; changing it lints every Dockerfile.
HADOLINT_CONFIG = ".hadolint.yaml"
# The git pathspecs lint-dockerfiles in scripts/ci.sh lints; `*` also matches `/` in a git pathspec.
DOCKERFILE_PATHSPECS = ("Dockerfile", "Dockerfile.*", "*/Dockerfile", "*/Dockerfile.*")
# Files Vitest can trace imports of; others, such as package.json, make it run every test.
VITEST_SOURCES = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")

# A git run: (exit status, stdout, stderr).
Git = Callable[[list[str]], tuple[int, str, str]]
Exists = Callable[[str], bool]


class GitError(RuntimeError):
    """A git command needed to find the changed files failed."""


@dataclass(frozen=True)
class Step:
    title: str
    command: tuple[str, ...]
    cwd: str = "."


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]
    notes: tuple[str, ...]


def _git(args: list[str]) -> tuple[int, str, str]:
    result = subprocess.run(  # noqa: S603 - fixed git subcommands
        [shutil.which("git") or "git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


def changed_files(
    base: str, git: Git, *, tracked_only: bool = False
) -> tuple[list[str], list[str]]:
    """Return every changed path, deleted ones included, and notes on what was not compared.

    Raises:
        GitError: when a git command other than the lookup of ``base`` fails.
    """
    notes = []
    # -z prints paths unquoted and NUL-separated, so any file name survives. --no-renames lists
    # a rename as its deleted and its added path, so the area it left is checked too.
    diff = ["diff", "--name-only", "-z", "--no-renames"]
    commands = []
    if git(["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"])[0] != 0:
        notes.append(f"{base} not found; only staged, unstaged, and untracked files are checked.")
    else:
        commands.append([*diff, f"{base}...HEAD"])
    commands += [[*diff, "--cached"], diff]
    if not tracked_only:
        commands.append(["ls-files", "-z", "--others", "--exclude-standard"])
    files: set[str] = set()
    for command in commands:
        status, out, err = git(command)
        if status != 0:
            raise GitError(f"git {' '.join(command)} failed ({status}): {err.strip()}")
        files.update(path for path in out.split("\0") if path)
    return sorted(files), notes


def tracked_dockerfiles(git: Git) -> list[str]:
    """Return the tracked Dockerfiles that lint-dockerfiles in scripts/ci.sh lints.

    Raises:
        GitError: when git ls-files fails.
    """
    command = ["ls-files", "-z", "--", *DOCKERFILE_PATHSPECS]
    status, out, err = git(command)
    if status != 0:
        raise GitError(f"git {' '.join(command)} failed ({status}): {err.strip()}")
    return [path for path in out.split("\0") if path]


def _is_test_file(path: str) -> bool:
    # The python_files pattern of [tool.pytest.ini_options] in pyproject.toml.
    name = PurePosixPath(path).name
    return name.startswith("test_") and name.endswith(".py")


def candidate_tests(path: str) -> list[str]:
    """The test files that would test the source file ``path``, by the suite's layout."""
    for prefix, test_dirs in TEST_LOCATIONS:
        if not path.startswith(prefix):
            continue
        relative = PurePosixPath(path[len(prefix) :])
        name = f"test_{relative.stem}.py"
        candidates = [f"{test_dir}{relative.with_name(name).as_posix()}" for test_dir in test_dirs]
        if prefix != "src/qdash/":
            candidates.append(f"{test_dirs[0]}{name}")
        return list(dict.fromkeys(candidates))
    return []


def related_tests(python_files: Iterable[str], exists: Exists) -> tuple[list[str], list[str]]:
    """Return the existing test files to run, and the source files that have none.

    A deleted source file still runs its test file when that remains.
    """
    tests: set[str] = set()
    unmatched = []
    for path in python_files:
        if _is_test_file(path):
            if exists(path):
                tests.add(path)
            continue
        found = [candidate for candidate in candidate_tests(path) if exists(candidate)]
        tests.update(found)
        if not found:
            unmatched.append(path)
    return sorted(tests), unmatched


def _typecheck_files(python_files: list[str]) -> list[str]:
    return [
        path
        for path in python_files
        if any(path == root or path.startswith(f"{root}/") for root in TYPECHECK_ROOTS)
    ]


def _is_dockerfile(path: str) -> bool:
    """Match the names of DOCKERFILE_PATHSPECS: Dockerfile and Dockerfile.* in any directory."""
    name = PurePosixPath(path).name
    return name == "Dockerfile" or name.startswith("Dockerfile.")


def build_plan(
    files: list[str],
    exists: Exists,
    xdist_args: Callable[[], list[str]],
    tracked_dockerfiles: Iterable[str] = (),
) -> Plan:
    """Plan the checks for ``files``.

    ``tracked_dockerfiles`` matters only when ``files`` holds the hadolint policy: every one of
    them is linted then, together with the changed Dockerfiles that git does not track yet.
    """
    steps: list[Step] = []
    notes: list[str] = []

    changed_python = [path for path in files if path.endswith(".py")]
    # Tools get only the files that still exist; a deletion can still pick tests and areas.
    python_files = [path for path in changed_python if exists(path)]
    if python_files:
        # --force-exclude applies Ruff's own exclude list to the explicit paths, as `ruff .` does.
        ruff = ("uv", "run", "ruff")
        steps.append(Step("Ruff lint", (*ruff, "check", "--force-exclude", *python_files)))
        steps.append(
            Step("Ruff format", (*ruff, "format", "--check", "--force-exclude", *python_files))
        )
        typed = _typecheck_files(python_files)
        if typed:
            # --force-exclude applies [tool.ty.src] exclude to the explicit paths as well.
            steps.append(Step("ty", ("uv", "run", "ty", "check", "--force-exclude", *typed)))
    if changed_python:
        tests, unmatched = related_tests(changed_python, exists)
        if tests:
            parallel = xdist_args() if len(tests) > XDIST_THRESHOLD else []
            steps.append(
                Step(
                    f"pytest ({len(tests)} file{'' if len(tests) == 1 else 's'})",
                    ("uv", "run", "pytest", *tests, *parallel, *PYTEST_FLAGS),
                )
            )
        if unmatched:
            notes.append("No test file matches these Python files: " + ", ".join(unmatched))

    ui_files = [path[len("ui/") :] for path in files if path.startswith("ui/")]
    if ui_files:
        steps.append(Step("UI typecheck", ("bun", "run", "typecheck"), "ui"))
        steps.append(Step("UI lint", ("bun", "run", "lint"), "ui"))
        steps.append(Step("UI format", ("bun", "run", "fmt:check"), "ui"))
        sources = [
            path for path in ui_files if path.endswith(VITEST_SOURCES) and exists(f"ui/{path}")
        ]
        if sources:
            steps.append(
                Step(
                    "UI related tests",
                    ("bunx", "vp", "test", "related", "--run", "--passWithNoTests", *sources),
                    "ui",
                )
            )

    if any(path.startswith(TS_LINT_PREFIXES) or path == TS_LINT_CONFIG for path in files):
        steps.append(Step("TypeScript packages format", ("bun", "run", "fmt:ts:check")))
        steps.append(Step("TypeScript packages lint", ("bun", "run", "lint:ts")))

    dockerfiles = {path for path in files if _is_dockerfile(path)}
    if HADOLINT_CONFIG in files:
        dockerfiles.update(tracked_dockerfiles)
    linted = sorted(path for path in dockerfiles if exists(path))
    if linted:
        steps.append(Step("hadolint", ("hadolint", *linted)))

    tasks: list[str] = []
    for prefix, names in PACKAGE_TASKS:
        if any(path.startswith(prefix) for path in files):
            tasks.extend(name for name in names if name not in tasks)
    steps.extend(Step(name, (CI, name)) for name in tasks)
    return Plan(tuple(steps), tuple(notes))


def _xdist_args() -> list[str]:
    result = subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(ROOT / "scripts/check_resources.py"), "--pytest-xdist-args"],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.split()


def _run_step(step: Step) -> int:
    return subprocess.run(step.command, cwd=ROOT / step.cwd, check=False).returncode  # noqa: S603


def _describe(step: Step) -> str:
    where = "" if step.cwd == "." else f"(cd {step.cwd} && "
    return f"{where}{shlex.join(step.command)}{')' if where else ''}"


def run(plan: Plan, runner: Callable[[Step], int], *, dry_run: bool) -> int:
    failed = []
    for step in plan.steps:
        print(f"\n==> {step.title}: {_describe(step)}", flush=True)
        if dry_run:
            continue
        if runner(step) != 0:
            failed.append(step.title)
    if failed:
        print(f"\nFailed: {', '.join(failed)}")
        return 1
    return 0


# Workspace manifests, generated code and tool configuration retain the full gate.
FRONTEND_SOURCES = {
    "runtime-ts": ("agent-runtime/src/", "agent-runtime/test/"),
    "pi": (
        "packages/pi-qdash/extensions/",
        "packages/pi-qdash/tests/",
        "packages/pi-qcaleval/extensions/",
        "packages/pi-qcaleval/tests/",
        "packages/qdash-mcp/src/",
        "packages/qdash-mcp/test/",
    ),
    "agent-ui-spec": ("packages/agent-ui-spec/src/",),
    "client-ts": ("clients/typescript/src/", "clients/typescript/tests/"),
    "sdk-ts": ("sdks/typescript/src/", "sdks/typescript/tests/"),
}
FEATURE_PREFIX = "ui/src/features/"


def frontend_tasks(areas: set[str]) -> list[str]:
    """Include downstream consumers in build order."""
    tasks = []
    if "client-ts" in areas:
        tasks.extend(("build-client-ts", "test-client-ts"))
    if "sdk-ts" in areas:
        tasks.append("check-sdk-ts-package")
    if areas & {"pi", "sdk-ts"}:
        tasks.append("ci-pi-packages")
    if areas & {"pi", "sdk-ts", "runtime-ts", "agent-ui-spec"}:
        tasks.append("ci-agent-runtime")
    return tasks


def ui_scope(areas: set[str], root: Path = ROOT) -> tuple[str, list[str]]:
    """Include every test of the feature alongside Vitest's static import matches."""
    if areas & {"ui", "agent-ui-spec"}:
        return "all", []
    sources = {path for path in areas if path.startswith(FEATURE_PREFIX)}
    if not sources:
        return "skip", []
    if any(not (root / path).is_file() for path in sources):
        return "all", []
    features = {path.split("/")[3] for path in sources}
    for feature in features:
        directory = root / FEATURE_PREFIX / feature
        tests = {
            path.relative_to(root).as_posix()
            for path in directory.rglob("*.test.*")
            if path.suffix in {".ts", ".tsx"}
        }
        if not tests:
            return "all", []
        sources.update(tests)
    # CI passes the list as one space-separated step output. Keep it bounded and literal.
    if sum(map(len, sources)) > 24000 or any(
        not re.fullmatch(r"[a-zA-Z0-9_./-]+", path) for path in sources
    ):
        return "all", []
    return "related", sorted(path.removeprefix("ui/") for path in sources)


def push_area(path: str) -> str | None:
    """Unknown paths require the full suite, even when other paths are well understood."""
    if path.startswith("plugins/"):
        plugin, _, relative = path.removeprefix("plugins/").partition("/")
        if plugin in WORKSPACE_PLUGINS | OFFLINE_PLUGINS and relative.startswith(
            ("src/", "tests/")
        ):
            return plugin
        return None
    if path in {"AGENTS.md", "README.md", "CHANGELOG.md", "CONTRIBUTING.md"}:
        return "markdown"
    if path.startswith("docs/src/content/docs/") and path.endswith((".md", ".mdx")):
        return "docs"
    if path.startswith(("clients/typescript/src/generated/", "sdks/typescript/src/_generated/")):
        return None
    for area, prefixes in FRONTEND_SOURCES.items():
        if path.startswith(prefixes):
            return area
    if path.startswith(FEATURE_PREFIX) and path.count("/") >= 4 and path.endswith((".ts", ".tsx")):
        return path
    if path.startswith("ui/src/") and not path.startswith(("ui/src/client/", "ui/src/schemas/")):
        return "ui"
    if path.endswith(".py") and not path.endswith("/conftest.py"):
        if path.startswith(("src/qdash/common/plugins/", "src/qdash/workflow/backends/")):
            return None
        # The command and the runtime tests exercise each other, so either change runs both.
        if path.startswith(
            ("src/qdash/runtime/", "tests/qdash/runtime/", "src/qdash/cli/", "tests/qdash/cli/")
        ):
            return "runtime"
        if path.startswith(API_SERVICES) and not path.endswith("/__init__.py"):
            return path
        if path.startswith(API_TESTS + "/") and path.rsplit("/", 1)[-1].startswith("test_"):
            return path
        if path.startswith(("src/qdash/api/services/", "tests/qdash/api/")):
            return "api"
        if path.startswith(
            (
                "src/qdash/workflow/execution/",
                "src/qdash/workflow/planning/",
                "tests/qdash/workflow/",
            )
        ):
            return "workflow"
        if path.startswith("tests/qdash/") or (
            path.startswith("src/qdash/") and not path.startswith("src/qdash/api/")
        ):
            return "core"
    return None


def docs_steps() -> tuple[Step, ...]:
    # The full check does not build the documentation site.
    return (
        Step("Docs dependencies", ("bun", "install", "--frozen-lockfile"), "docs"),
        Step("Docs", (CI, "check-docs", "check-docs-links")),
    )


def offline_steps(plugins: set[str]) -> tuple[Step, ...]:
    return tuple(
        Step(
            f"Offline tests for {plugin}",
            (
                "env",
                f"PYTHONPATH=plugins/{plugin}/src",
                "uv",
                "run",
                "--no-sync",
                "pytest",
                f"plugins/{plugin}/tests",
                "-q",
                "-m",
                "not real_backend",
            ),
        )
        for plugin in sorted(plugins & OFFLINE_PLUGINS)
    )


API_TESTS = "tests/qdash/api"
API_SERVICES = "src/qdash/api/services/"


def api_changes(areas: set[str]) -> list[str]:
    """Return only literal paths safe to pass through GitHub step outputs."""
    if areas & {"api", "core"}:
        return []
    paths = sorted(path for path in areas if path.startswith((API_SERVICES, API_TESTS + "/")))
    if sum(map(len, paths)) > 24000 or any(not re.fullmatch(r"[a-zA-Z0-9_./-]+", p) for p in paths):
        return []
    return paths


def _tach_dependents() -> dict[str, list[str]]:
    # Run the locked executable directly so planning never syncs or mutates a worktree.
    result = subprocess.run(  # noqa: S603 - the workspace's locked dev tool
        [str(ROOT / ".venv/bin/tach"), "map", "--direction", "dependents"],
        cwd=ROOT,
        env={"RAYON_NUM_THREADS": "2", **os.environ},
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    graph = json.loads(result.stdout)
    if not isinstance(graph, dict) or not all(
        isinstance(values, list) and all(isinstance(value, str) for value in values)
        for values in graph.values()
    ):
        raise ValueError("invalid Tach dependency map")
    return cast(dict[str, list[str]], graph)


def related_api_tests(paths: list[str]) -> set[str] | None:
    """Preserve the entire API suite on any uncertainty, including deletions."""
    if not paths or any(not (ROOT / path).is_file() for path in paths):
        return None
    services = {path for path in paths if path.startswith(API_SERVICES)}
    if not services:
        return None
    try:
        graph = _tach_dependents()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"Tach unavailable ({exc}). Keeping the API suite.", file=sys.stderr)
        return None

    def is_test(path: str) -> bool:
        return (
            path.startswith(API_TESTS + "/")
            and path.rsplit("/", 1)[-1].startswith("test_")
            and path.endswith(".py")
        )

    # Indirect imports through the app factory can reach unrelated tests even when the
    # changed service itself has no direct coverage.
    if any(not any(map(is_test, graph.get(service, []))) for service in services):
        return None
    seen = set(paths)
    pending = list(services)
    while pending:
        for dependent in graph.get(pending.pop(), []):
            if dependent not in seen:
                seen.add(dependent)
                pending.append(dependent)
    tests = {path for path in seen if is_test(path)}
    if not tests or any(not (ROOT / path).is_file() for path in tests):
        return None
    return tests


def python_suites(areas: set[str]) -> list[str]:
    """Return workspace pytest paths shared by local checks and develop PRs."""
    if any(path.startswith((API_SERVICES, API_TESTS + "/")) for path in areas):
        areas = areas | {"api"}
    if "core" in areas:
        # Shared code can affect every Core suite, including compatibility and infra.
        suites = ["tests"]
    else:
        suites = [f"tests/qdash/{area}" for area in sorted(areas & {"api", "workflow", "runtime"})]
        if suites:
            suites.append("tests/infra/test_xdist_groups.py")
        if "runtime" in areas:
            suites.extend(
                (
                    "tests/qdash/cli",
                    "tests/infra/test_architecture_boundaries.py",
                    "tests/infra/test_runtime_config_scaffold_parity.py",
                    "tests/infra/test_runtime_parity.py",
                )
            )
        if "api" in areas:
            suites.append("tests/infra/test_api_import_boundaries.py")
        if "workflow" in areas:
            suites.extend(("tests/compatibility", "tests/infra/test_plugin_boundary_guardrails.py"))
    plugins = areas & (WORKSPACE_PLUGINS | OFFLINE_PLUGINS)
    if plugins & QUBEX:
        # The emulator imports Qubex and the Qubex tests exercise the emulator.
        plugins.update(QUBEX)
    if plugins:
        if "core" not in areas and "workflow" not in areas:
            suites.append("tests/infra/test_plugin_boundary_guardrails.py")
        suites.extend(f"plugins/{plugin}/tests" for plugin in sorted(plugins & WORKSPACE_PLUGINS))
    return suites


def affected_plan(areas: set[str]) -> Plan:
    steps = [Step("Secret scan", (CI, "scan-leaks-local"))]
    suites = python_suites(areas)
    if API_TESTS in suites:
        selected = related_api_tests(api_changes(areas))
        if selected is not None:
            suites.remove(API_TESTS)
            suites.extend(sorted(selected))
    if areas & QUBEX:
        steps.append(
            Step(
                "Task catalog",
                ("uv", "run", "--all-packages", "scripts/generate_task_catalog.py", "--check"),
            )
        )
    if suites:
        if areas & {"core", "workflow"}:
            steps.append(Step("Plugin SDK API", (CI, "check-plugin-sdk-api")))
        steps.extend(
            (
                Step("Lint", ("uv", "run", "ruff", "check", ".")),
                Step("Format", ("uv", "run", "ruff", "format", "--check", ".")),
                Step("Types", (CI, "ci-typecheck")),
                Step(
                    "Python tests", ("uv", "run", "pytest", *PYTEST_FLAGS, *_xdist_args(), *suites)
                ),
            )
        )
    steps.extend(offline_steps(areas))
    tasks = frontend_tasks(areas)
    if tasks:
        steps.append(Step("TypeScript packages", (CI, "ci-ts-lint", *tasks)))
    mode, sources = ui_scope(areas)
    if mode == "all":
        steps.append(Step("UI", (CI, "ci-ui")))
    elif mode == "related":
        steps.append(Step("UI static checks", (CI, "ci-ui-static")))
        steps.append(
            Step(
                "UI related tests",
                (
                    "bunx",
                    "vp",
                    "test",
                    "related",
                    "--run",
                    "--maxWorkers=" + os.environ.get("QDASH_VITEST_WORKERS", "2"),
                    *sources,
                ),
                "ui",
            )
        )
    if "docs" in areas:
        steps.extend(docs_steps())
    return Plan(tuple(steps), ())


def check_push(*, host: bool, dry_run: bool) -> int:
    base = os.environ.get("LEAKS_BASE") or DEFAULT_BASE
    try:
        files, notes = changed_files(base, _git, tracked_only=True)
    except GitError as exc:
        print(f"check: {exc}", file=sys.stderr)
        return 2
    if notes:
        print(f"Cannot resolve {base}. Fetch the push target first.", file=sys.stderr)
        return 2
    print(f"Tracked changes against {base}: {len(files)}. Stage new files before checking.")
    areas = set()
    unknown = []
    for path in files:
        area = push_area(path)
        if area is None:
            unknown.append(path)
            if path.startswith("plugins/"):
                areas.add(path.split("/")[1])
        else:
            areas.add(area)
    if unknown:
        full = ("mise", "run", "check-full") if host else (CI, "check")
        extra = docs_steps() if "docs" in areas else ()
        plan = Plan((Step(f"Full check for {unknown[0]}", full), *offline_steps(areas), *extra), ())
        return run(plan, _run_step, dry_run=dry_run)

    # Keep concurrent worktrees within a smaller budget. Full checks use the usual profile.
    os.environ.setdefault("QDASH_CHECK_PROFILE", "low")
    plan = affected_plan(areas)
    return run(plan, _run_step, dry_run=dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        default=None,
        help=f"ref the branch is compared with (default: $CHECK_FAST_BASE or {DEFAULT_BASE})",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan, run nothing")
    parser.add_argument("--push", choices=("host", "container"))
    args = parser.parse_args(argv)
    if args.push:
        if args.base is not None:
            parser.error("Set LEAKS_BASE to select the same target for checks and the leak scan.")
        return check_push(host=args.push == "host", dry_run=args.dry_run)

    args.base = args.base or os.environ.get("CHECK_FAST_BASE") or DEFAULT_BASE
    started = time.monotonic()

    def exists(path: str) -> bool:
        return (ROOT / path).is_file()

    try:
        files, notes = changed_files(args.base, _git)
        # A policy change lints every Dockerfile, not only the changed ones.
        tracked = tracked_dockerfiles(_git) if HADOLINT_CONFIG in files else []
    except GitError as exc:
        print(f"check-fast: {exc}", file=sys.stderr)
        return 2
    print(f"Changed files ({len(files)}) against {args.base}:")
    for path in files:
        print(f"  {path}{'' if exists(path) else ' (deleted)'}")
    plan = build_plan(files, exists, _xdist_args, tracked)
    for note in (*notes, *plan.notes):
        print(f"Note: {note}")
    if not plan.steps:
        print("No checks apply to these changes.")
        return 0

    status = run(plan, _run_step, dry_run=args.dry_run)
    verb = "planned" if args.dry_run else "finished"
    print(f"\ncheck-fast {verb} in {time.monotonic() - started:.1f}s.")
    print(
        "Run 'mise run check' (or './scripts/ci.sh check-affected' in the DevContainer) "
        "before pushing."
    )
    return status


if __name__ == "__main__":
    sys.exit(main())
