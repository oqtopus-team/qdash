"""check-fast picks the checks and tests that the changed files can affect."""

import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_fast", ROOT / "scripts/check_fast.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cf = _load()
XDIST = ["-n", "4", "--dist", "loadgroup"]


def _plan(
    files: list[str], existing: set[str] | None = None, deleted: frozenset[str] = frozenset()
) -> Any:
    """Plan for ``files``; each exists unless ``deleted``, and so does each of ``existing``."""
    every = (set(files) | (existing or set())) - deleted
    return cf.build_plan(files, every.__contains__, lambda: XDIST)


def _commands(
    files: list[str], existing: set[str] | None = None, deleted: frozenset[str] = frozenset()
) -> dict[str, tuple[str, ...]]:
    return {step.title: step.command for step in _plan(files, existing, deleted).steps}


@pytest.mark.parametrize(
    ("source", "candidates"),
    [
        (
            "src/qdash/api/services/run_ledger.py",
            [
                "tests/qdash/api/services/test_run_ledger.py",
                "tests/api/services/test_run_ledger.py",
            ],
        ),
        ("scripts/check_resources.py", ["tests/scripts/test_check_resources.py"]),
        (
            "clients/python/src/qdash/client/agent/runner.py",
            ["clients/python/tests/agent/test_runner.py", "clients/python/tests/test_runner.py"],
        ),
        ("sdks/python/src/qdash/sdk/config.py", ["sdks/python/tests/test_config.py"]),
        ("sdks/python/src/qdash/calibration/sweep.py", ["sdks/python/tests/test_sweep.py"]),
        ("docs/conf.py", []),
    ],
)
def test_sources_map_to_the_test_files_of_the_suite_layout(
    source: str, candidates: list[str]
) -> None:
    assert cf.candidate_tests(source) == candidates


def test_related_tests_keep_changed_tests_and_report_sources_without_one() -> None:
    existing = {"tests/scripts/test_check_resources.py", "tests/qdash/api/test_app_factory.py"}

    tests, unmatched = cf.related_tests(
        [
            "tests/qdash/api/test_app_factory.py",
            "scripts/check_resources.py",
            "src/qdash/api/new_module.py",
            "tests/qdash/api/conftest.py",
        ],
        existing.__contains__,
    )

    assert tests == ["tests/qdash/api/test_app_factory.py", "tests/scripts/test_check_resources.py"]
    assert unmatched == ["src/qdash/api/new_module.py", "tests/qdash/api/conftest.py"]


def test_python_changes_run_ruff_ty_and_their_tests_in_one_process() -> None:
    files = ["src/qdash/api/app/factory.py", "scripts/check_resources.py"]

    commands = _commands(
        files, {"tests/qdash/api/app/test_factory.py", "tests/scripts/test_check_resources.py"}
    )

    assert commands["Ruff lint"] == ("uv", "run", "ruff", "check", "--force-exclude", *files)
    assert commands["Ruff format"][-3:] == ("--check", "--force-exclude", *files)[-3:]
    # scripts/ is not type-checked by ci-typecheck either.
    assert commands["ty"] == (
        "uv",
        "run",
        "ty",
        "check",
        "--force-exclude",
        "src/qdash/api/app/factory.py",
    )
    pytest_command = commands["pytest (2 files)"]
    assert pytest_command[3:5] == (
        "tests/qdash/api/app/test_factory.py",
        "tests/scripts/test_check_resources.py",
    )
    assert "-n" not in pytest_command
    assert pytest_command[-len(cf.PYTEST_FLAGS) :] == cf.PYTEST_FLAGS


def test_more_than_three_test_files_start_xdist_workers() -> None:
    tests = [f"tests/qdash/test_{name}.py" for name in "abcd"]

    three = _commands(tests[:3])["pytest (3 files)"]
    four = _commands(tests)["pytest (4 files)"]

    assert "-n" not in three
    assert four[3:7] == tuple(tests)
    assert four[7:11] == tuple(XDIST)


def test_ty_leaves_excluded_paths_to_its_own_configuration() -> None:
    template = "src/qdash/api/metric_runtime/templates/zx90.py"

    commands = _commands([template])

    # ty drops the path itself, because --force-exclude applies [tool.ty.src] exclude.
    assert commands["ty"][-2:] == ("--force-exclude", template)
    assert "Ruff lint" in commands


def test_ty_skips_paths_outside_the_typecheck_roots() -> None:
    assert "ty" not in _commands(["scripts/check_resources.py"])


def test_ui_changes_run_the_ui_checks_and_only_code_files_through_vitest() -> None:
    commands = _commands(["ui/src/lib/utils/clipboard.ts", "ui/package.json"])

    assert commands["UI typecheck"] == ("bun", "run", "typecheck")
    assert commands["UI lint"] == ("bun", "run", "lint")
    assert commands["UI format"] == ("bun", "run", "fmt:check")
    # Vitest relates package.json to every test, so it is left out.
    assert commands["UI related tests"] == (
        "bunx",
        "vp",
        "test",
        "related",
        "--run",
        "--passWithNoTests",
        "src/lib/utils/clipboard.ts",
    )
    assert all(step.cwd == "ui" for step in _plan(["ui/package.json"]).steps)


def test_ui_changes_without_code_run_no_vitest() -> None:
    assert "UI related tests" not in _commands(["ui/package.json"])


@pytest.mark.parametrize(
    ("path", "tasks"),
    [
        ("clients/typescript/src/client.ts", ["build-client-ts", "test-client-ts"]),
        ("sdks/typescript/src/index.ts", ["check-sdk-ts-package"]),
        ("packages/pi-qdash/extensions/index.ts", ["ci-pi-packages"]),
        ("packages/pi-qcaleval/extensions/index.ts", ["ci-pi-packages"]),
        ("agent-runtime/src/server.ts", ["ci-agent-runtime"]),
    ],
)
def test_typescript_package_changes_run_the_package_task(path: str, tasks: list[str]) -> None:
    commands = _commands([path])

    assert list(commands) == [
        "TypeScript packages format",
        "TypeScript packages lint",
        *tasks,
    ]
    assert commands["TypeScript packages format"] == ("bun", "run", "fmt:ts:check")
    assert commands["TypeScript packages lint"] == ("bun", "run", "lint:ts")
    assert all(commands[name] == ("./scripts/ci.sh", name) for name in tasks)


def test_root_vite_config_changes_run_the_typescript_package_lint() -> None:
    assert list(_commands(["vite.config.ts"])) == [
        "TypeScript packages format",
        "TypeScript packages lint",
    ]


def test_ui_changes_leave_out_the_typescript_package_lint() -> None:
    assert "TypeScript packages lint" not in _commands(["ui/vite.config.ts"])


def test_a_mixed_change_runs_each_check_once() -> None:
    commands = _commands(
        [
            "packages/pi-qdash/extensions/a.ts",
            "packages/pi-qcaleval/extensions/b.ts",
            "sdks/python/tests/test_sdk_config.py",
            "ui/src/app/page.tsx",
        ]
    )

    assert list(commands) == [
        "Ruff lint",
        "Ruff format",
        "ty",
        "pytest (1 file)",
        "UI typecheck",
        "UI lint",
        "UI format",
        "UI related tests",
        "TypeScript packages format",
        "TypeScript packages lint",
        "ci-pi-packages",
    ]


def test_dockerfile_changes_run_hadolint_on_the_remaining_dockerfiles() -> None:
    commands = _commands(
        ["Dockerfile", "plugins/qdash-qm/Dockerfile.api", "ui/Dockerfile", "compose.yaml"],
        deleted=frozenset({"ui/Dockerfile"}),
    )

    assert commands["hadolint"] == ("hadolint", "Dockerfile", "plugins/qdash-qm/Dockerfile.api")


def test_a_hadolint_policy_change_lints_every_tracked_and_changed_dockerfile() -> None:
    tracked = ["Dockerfile", "ui/Dockerfile", "plugins/qdash-qm/Dockerfile.api"]
    files = [".hadolint.yaml", "Dockerfile", "plugins/new/Dockerfile"]
    every = set(files) | set(tracked)

    plan = cf.build_plan(files, every.__contains__, lambda: XDIST, tracked)

    assert {step.title: step.command for step in plan.steps} == {
        "hadolint": (
            "hadolint",
            "Dockerfile",
            "plugins/new/Dockerfile",
            "plugins/qdash-qm/Dockerfile.api",
            "ui/Dockerfile",
        )
    }


def test_tracked_dockerfiles_use_the_pathspecs_of_lint_dockerfiles() -> None:
    git = _git(
        {"ls-files -z -- " + " ".join(cf.DOCKERFILE_PATHSPECS): (0, "Dockerfile\0ui/Dockerfile\0")}
    )

    assert cf.tracked_dockerfiles(git) == ["Dockerfile", "ui/Dockerfile"]
    script = (ROOT / "scripts/ci.sh").read_text()
    assert (
        " ".join(f"'{spec}'" if "*" in spec else spec for spec in cf.DOCKERFILE_PATHSPECS) in script
    )


def test_main_lints_tracked_dockerfiles_when_the_hadolint_policy_changes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cf, "changed_files", lambda _base, _git: ([".hadolint.yaml"], []))
    monkeypatch.setattr(cf, "tracked_dockerfiles", lambda _git: ["Dockerfile"])

    assert cf.main(["--dry-run"]) == 0
    assert "hadolint Dockerfile" in capsys.readouterr().out


@pytest.mark.parametrize(
    "files", [[], ["docs/src/content/docs/developer-guide/development-flow.mdx", "README.md"]]
)
def test_changes_without_code_plan_nothing(files: list[str]) -> None:
    plan = _plan(files)

    assert plan.steps == ()
    assert plan.notes == ()


def _git(listings: dict[str, tuple[int, str]], base_found: bool = True) -> Any:
    seen: list[list[str]] = []

    def git(args: list[str]) -> tuple[int, str, str]:
        seen.append(args)
        if args[0] == "rev-parse":
            return (0 if base_found else 1), "", ""
        status, out = listings.get(" ".join(args), (0, ""))
        return status, out, "fatal: broken" if status else ""

    git.seen = seen  # ty: ignore[missing-attribute]
    return git


def test_changed_files_merge_every_source_and_keep_deleted_paths() -> None:
    diff = "diff --name-only -z --no-renames"
    git = _git(
        {
            f"{diff} origin/develop...HEAD": (0, "a.py\0ui/src/gone.ts\0"),
            f"{diff} --cached": (0, "a.py\0b.py\0"),
            diff: (0, "c d.py\0"),
            "ls-files -z --others --exclude-standard": (0, "new\nline.py\0"),
        }
    )

    files, notes = cf.changed_files("origin/develop", git)

    assert files == ["a.py", "b.py", "c d.py", "new\nline.py", "ui/src/gone.ts"]
    assert notes == []


def test_a_missing_base_skips_the_branch_diff_with_a_note() -> None:
    git = _git({"diff --name-only -z --no-renames": (0, "x.py\0")}, base_found=False)

    files, notes = cf.changed_files("origin/missing", git)

    assert files == ["x.py"]
    assert notes and "origin/missing not found" in notes[0]
    assert not any("origin/missing...HEAD" in arg for args in git.seen for arg in args)


def test_a_failing_git_command_is_an_error_not_an_empty_change_set() -> None:
    git = _git({"ls-files -z --others --exclude-standard": (128, "")})

    with pytest.raises(cf.GitError, match=r"git ls-files .* failed \(128\): fatal: broken"):
        cf.changed_files("origin/develop", git)


def test_main_exits_2_when_git_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cf, "_git", _git({"diff --name-only -z --no-renames --cached": (128, "")}))

    assert cf.main(["--dry-run"]) == 2
    captured = capsys.readouterr()
    assert "check-fast: git diff --name-only -z --no-renames --cached failed" in captured.err
    assert "No checks apply" not in captured.out


def test_a_deleted_ui_file_runs_the_ui_checks_without_vitest() -> None:
    commands = _commands(["ui/src/lib/gone.ts"], deleted=frozenset({"ui/src/lib/gone.ts"}))

    assert list(commands) == ["UI typecheck", "UI lint", "UI format"]


def test_a_deleted_ui_file_is_left_out_of_the_vitest_files() -> None:
    files = ["ui/src/lib/gone.ts", "ui/src/lib/kept.ts"]

    commands = _commands(files, deleted=frozenset({"ui/src/lib/gone.ts"}))

    assert commands["UI related tests"][-1:] == ("src/lib/kept.ts",)


@pytest.mark.parametrize(
    ("path", "task"),
    [
        ("agent-runtime/src/gone.ts", "ci-agent-runtime"),
        ("clients/typescript/src/gone.ts", "test-client-ts"),
        ("sdks/typescript/src/gone.ts", "check-sdk-ts-package"),
        ("packages/pi-qcaleval/extensions/gone.ts", "ci-pi-packages"),
    ],
)
def test_a_deleted_package_file_still_runs_the_package_task(path: str, task: str) -> None:
    assert task in _commands([path], deleted=frozenset({path}))


def test_a_deleted_python_source_runs_its_remaining_test_but_no_linters() -> None:
    gone = "src/qdash/api/services/run_ledger.py"
    test = "tests/qdash/api/services/test_run_ledger.py"

    commands = _commands([gone], existing={test}, deleted=frozenset({gone}))

    assert list(commands) == ["pytest (1 file)"]
    assert commands["pytest (1 file)"][3] == test


def test_a_deleted_test_file_is_not_run() -> None:
    gone = "tests/qdash/api/test_gone.py"

    assert _commands([gone], deleted=frozenset({gone})) == {}


def test_dry_run_prints_every_command_and_runs_none(capsys: pytest.CaptureFixture[str]) -> None:
    plan = _plan(["ui/src/app/page.tsx", "agent-runtime/src/server.ts"])
    ran: list[Any] = []

    def runner(step: Any) -> int:
        ran.append(step)
        return 0

    status = cf.run(plan, runner, dry_run=True)

    out = capsys.readouterr().out
    assert status == 0
    assert ran == []
    assert "==> UI typecheck: (cd ui && bun run typecheck)" in out
    assert "==> ci-agent-runtime: ./scripts/ci.sh ci-agent-runtime" in out


def test_a_failing_step_fails_the_run_after_the_others_finish(
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = _plan(["ui/src/app/page.tsx"])
    ran: list[str] = []

    def runner(step: Any) -> int:
        ran.append(step.title)
        return 1 if step.title == "UI lint" else 0

    status = cf.run(plan, runner, dry_run=False)

    assert status == 1
    assert ran == ["UI typecheck", "UI lint", "UI format", "UI related tests"]
    assert "Failed: UI lint" in capsys.readouterr().out


def test_typecheck_roots_match_ci_typecheck(tmp_path: Path) -> None:
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\necho "$*"\n')
    uv.chmod(0o755)
    result = subprocess.run(  # noqa: S603 - the repository script with a stub uv
        [ROOT / "scripts/ci.sh", "ci-typecheck"],
        env={"PATH": f"{tmp_path}:{Path(sys.executable).parent}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )

    command = result.stdout.splitlines()[0]
    assert command == " ".join(("run ty check", *cf.TYPECHECK_ROOTS))


def test_every_package_the_qdash_wheel_ships_beside_qdash_is_type_checked() -> None:
    """A package the wheel ships beside src/qdash would need its own type check root."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    shipped = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["only-include"]
    beside = [path for path in shipped if path.startswith("src/") and "/qdash/" not in path]
    assert [path for path in beside if path not in cf.TYPECHECK_ROOTS] == []


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock",
        "mise.toml",
        "mise/tasks/check.toml",
        "src/qdash/api/routers/jobs.py",
        "src/qdash/api/schemas/jobs.py",
        "src/qdash/common/plugins/registry.py",
        "sdks/plugin-python/src/qdash/plugin_sdk/events.py",
        "plugins/qdash-qubex/pyproject.toml",
        "plugins/new-backend/src/plugin.py",
        "src/qdash/workflow/backends/adapters.py",
        "tests/qdash/runtime/conftest.py",
        "ui/src/client/jobs.ts",
        "unknown",
    ],
)
def test_any_unknown_path_selects_the_locked_full_check(
    path: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cf, "_git", lambda args: (0, f"ui/src/app.tsx\0{path}\0", ""))
    assert cf.main(["--push", "host", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "mise run check-full" in out
    assert "ci.sh ci-ui" not in out
    tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
    assert not tasks["check"].get("lock")
    assert tasks["check-full"]["lock"] and tasks["check-full"]["run"] == "./scripts/ci.sh check"
    assert cf.main(["--push", "container", "--dry-run"]) == 0
    assert "./scripts/ci.sh check\n" in capsys.readouterr().out


def test_push_unions_branch_index_and_worktree_and_scans_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def git(args: list[str]) -> tuple[int, str, str]:
        assert args[0] != "ls-files"
        if args[0] == "rev-parse":
            return 0, "sha", ""
        assert "--no-renames" in args
        if args[-1] == "origin/main...HEAD":
            return 0, "ui/src/app.tsx\0src/qdash/api/services/jobs.py\0", ""
        if args[-1] == "--cached":
            return 0, "tests/qdash/runtime/test_cli.py\0docs/src/content/docs/a.mdx\0", ""
        return 0, "src/qdash/workflow/execution/job.py\0", ""

    monkeypatch.setenv("LEAKS_BASE", "origin/main")
    monkeypatch.setenv("QDASH_CHECK_PROFILE", "low")
    monkeypatch.setattr(cf, "_git", git)
    monkeypatch.setattr(cf, "_xdist_args", lambda: XDIST)
    assert cf.main(["--push", "host", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "plugins/" not in out
    for command in (
        "./scripts/ci.sh scan-leaks-local",
        "./scripts/ci.sh ci-typecheck",
        "uv run pytest",
        "tests/qdash/runtime",
        "tests/qdash/api",
        "tests/qdash/workflow",
        "tests/compatibility",
        "./scripts/ci.sh check-plugin-sdk-api",
        "./scripts/ci.sh ci-ui",
        "./scripts/ci.sh check-docs check-docs-links",
    ):
        assert out.count(command) == 1


def test_push_stops_on_missing_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cf, "_git", lambda args: (1, "", ""))
    assert cf.main(["--push", "host", "--dry-run"]) == 2


def test_readme_push_propagates_scan_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_CHECK_PROFILE", "low")
    monkeypatch.setattr(cf, "_git", lambda args: (0, "README.md\0", ""))
    ran = []

    def fail(step: Any) -> int:
        ran.append(step.command)
        return 1

    monkeypatch.setattr(cf, "_run_step", fail)
    assert cf.main(["--push", "host"]) == 1
    assert ran == [("./scripts/ci.sh", "scan-leaks-local")]


def test_full_gate_still_checks_changed_docs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = "mise.toml\0docs/src/content/docs/guide.mdx\0"
    monkeypatch.setattr(cf, "_git", lambda args: (0, paths, ""))
    assert cf.main(["--push", "host", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "mise run check-full" in out
    assert "./scripts/ci.sh check-docs check-docs-links" in out
    assert "./scripts/ci.sh scan-leaks-local" not in out


@pytest.mark.parametrize("path", ["src/qdash/cli/main.py", "src/qdash/runtime/server.py"])
def test_cli_and_runtime_changes_run_both_suites_and_their_guardrails(path: str) -> None:
    area = cf.push_area(path)
    assert area is not None
    assert {
        "tests/qdash/cli",
        "tests/qdash/runtime",
        "tests/infra/test_architecture_boundaries.py",
        "tests/infra/test_runtime_config_scaffold_parity.py",
        "tests/infra/test_runtime_parity.py",
    }.issubset(cf.python_suites({area}))


def test_push_rejects_a_different_base_from_the_scanner() -> None:
    with pytest.raises(SystemExit, match="2"):
        cf.main(["--push", "host", "--base", "origin/main"])


@pytest.mark.parametrize(
    "source",
    [
        "src/qdash/common/config/paths.py",
        "src/qdash/repository/jobs.py",
        "src/qdash/datamodel/jobs.py",
    ],
)
def test_shared_core_covers_other_core_suites_once_without_plugin_tests(
    source: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = f"{source}\0src/qdash/workflow/execution/run_tracking.py\0"
    monkeypatch.setattr(cf, "_git", lambda args: (0, paths, ""))
    monkeypatch.setattr(cf, "_xdist_args", lambda: XDIST)
    monkeypatch.setenv("QDASH_CHECK_PROFILE", "low")
    assert cf.main(["--push", "host", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "./scripts/ci.sh check-plugin-sdk-api" in out
    assert "check-full" not in out
    assert "plugins/" not in out
    assert "tests/qdash/workflow" not in out
    assert out.strip().endswith(" tests")


@pytest.mark.parametrize(
    ("plugin", "expected"),
    [
        ("qdash-qubex", {"qdash-qubex", "qdash-qubex-emulator"}),
        ("qdash-qubex-emulator", {"qdash-qubex", "qdash-qubex-emulator"}),
        ("qdash-slack", {"qdash-slack"}),
        *((name, {name}) for name in sorted(cf.OFFLINE_PLUGINS)),
    ],
)
def test_plugin_push_selects_dependent_suites_only(
    plugin: str, expected: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cf, "_xdist_args", lambda: XDIST)
    assert cf.push_area(f"plugins/{plugin}/src/plugin.py") == plugin
    assert cf.push_area(f"plugins/{plugin}/tests/conftest.py") == plugin
    plan = cf.affected_plan({plugin})
    args = [arg for step in plan.steps for arg in step.command]
    assert "tests/infra/test_plugin_boundary_guardrails.py" in args
    assert "tests" not in args
    assert {arg for arg in args if arg.endswith("/tests")} == {
        f"plugins/{name}/tests" for name in expected
    }
    assert ("scripts/generate_task_catalog.py" in args) == (plugin in cf.QUBEX)
    if plugin in cf.OFFLINE_PLUGINS:
        assert f"PYTHONPATH=plugins/{plugin}/src" in args
        assert "not real_backend" in args
        assert "--no-sync" in args


def test_mixed_plugin_and_core_changes_deduplicate_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cf, "_xdist_args", lambda: XDIST)
    plan = cf.affected_plan({"workflow", "qdash-slack", "qdash-qm", "qdash-qblox"})
    args = [arg for step in plan.steps for arg in step.command]
    assert args.count("tests/infra/test_plugin_boundary_guardrails.py") == 1
    assert args.count("tests/qdash/workflow") == 1
    assert args.count("plugins/qdash-slack/tests") == 1
    assert args.count("pytest") == 3


def test_full_gate_keeps_offline_plugins_outside_workspace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = "uv.lock\0plugins/qdash-qm/src/plugin.py\0plugins/qdash-laboneq/pyproject.toml\0"
    monkeypatch.setattr(cf, "_git", lambda args: (0, paths, ""))
    assert cf.main(["--push", "host", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "mise run check-full" in out
    assert "plugins/qdash-qm/tests" in out
    assert "plugins/qdash-laboneq/tests" in out


def test_feature_plan_includes_unchanged_siblings_and_restores_ui_after_deletion(
    tmp_path: Path,
) -> None:
    source = "ui/src/features/auth/Login.tsx"
    directory = (tmp_path / source).parent
    directory.mkdir(parents=True)
    (directory / "Login.test.tsx").touch()
    (directory / "other.test.ts").touch()
    area = cf.push_area(source)
    assert cf.ui_scope({area}, tmp_path) == ("all", [])
    (tmp_path / source).touch()
    assert cf.ui_scope({area}, tmp_path) == (
        "related",
        [
            "src/features/auth/Login.test.tsx",
            "src/features/auth/Login.tsx",
            "src/features/auth/other.test.ts",
        ],
    )


def test_mixed_typescript_and_ui_plan_keeps_both_areas() -> None:
    plan = cf.affected_plan({"ui", "runtime-ts", "sdk-ts"})
    assert [step.command for step in plan.steps] == [
        ("./scripts/ci.sh", "scan-leaks-local"),
        (
            "./scripts/ci.sh",
            "ci-ts-lint",
            "check-sdk-ts-package",
            "ci-pi-packages",
            "ci-agent-runtime",
        ),
        ("./scripts/ci.sh", "ci-ui"),
    ]


def test_tach_keeps_transitive_and_changed_api_tests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service = "src/qdash/api/services/a.py"
    direct = "tests/qdash/api/test_a.py"
    indirect = "tests/qdash/api/test_router.py"
    changed = "tests/qdash/api/test_other.py"
    router = "src/qdash/api/routers/a.py"
    graph = {service: [direct, router], router: [service, indirect]}
    monkeypatch.setattr(cf, "ROOT", tmp_path)
    monkeypatch.setattr(cf, "_tach_dependents", lambda: graph)
    monkeypatch.setattr(cf, "_xdist_args", lambda: XDIST)
    for path in (service, direct, indirect, changed):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    plan = cf.affected_plan({cf.push_area(service), cf.push_area(changed), "runtime"})
    command = next(step.command for step in plan.steps if step.title == "Python tests")
    assert {
        direct,
        indirect,
        changed,
        "tests/qdash/runtime",
        "tests/infra/test_api_import_boundaries.py",
    }.issubset(command)
    assert "tests/qdash/api" not in command
    graph[service] = [router]
    assert cf.related_api_tests([service]) is None


@pytest.mark.parametrize("extra", ["core", "api", "tests/qdash/api/test_unsafe\nname.py"])
def test_broad_or_unsafe_changes_disable_tach(extra: str) -> None:
    assert cf.api_changes({"src/qdash/api/services/service.py", extra}) == []


def test_missing_tach_or_deleted_service_keeps_api_suite(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable() -> None:
        raise FileNotFoundError

    monkeypatch.setattr(cf, "_tach_dependents", unavailable)
    assert cf.related_api_tests(["src/qdash/api/services/admin_bootstrap.py"]) is None
    assert cf.related_api_tests(["src/qdash/api/services/deleted.py"]) is None
    assert cf.push_area("src/qdash/api/services/__init__.py") == "api"
    assert cf.push_area("tests/qdash/api/_helper.py") == "api"
