"""scripts/ci.sh runs the tasks of the CI workflows and mise.toml."""

import importlib.util
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.mise_tasks import MISE_TASKS

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci.sh"

# Logs its command line, then fails when that contains $FAIL. /bin/sleep keeps parallel jobs
# overlapping long enough to notice.
STUB = """#!/bin/sh
line="$(basename "$0") $*"
echo "start $line" >>"$LOG"
/bin/sleep "${DELAY:-0}"
case "$line" in
  "bun run build:client") mkdir -p clients/typescript/dist && echo built >clients/typescript/dist/index.js ;;
  "bun run build:sdk") mkdir -p sdks/typescript/dist && echo built >sdks/typescript/dist/index.js ;;
esac
echo "end $line" >>"$LOG"
echo "output of $line"
if [ -n "$FAIL" ]; then
  case "$line" in *"$FAIL"*) exit 7 ;; esac
fi
"""
# The budget and manifest helpers run for real; every other Python script is only logged.
PYTHON_STUB = f"""#!/bin/sh
case "$1" in
  -c | *check_resources.py | *dist_manifest.py) exec "{sys.executable}" "$@" ;;
esac
. "$(dirname "$0")/stub"
"""


RESTORE_SIGNALS = (
    "import os, signal, sys;"
    "[signal.signal(sig, signal.SIG_DFL) for sig in (signal.SIGHUP, signal.SIGINT)];"
    "os.execv(sys.argv[1], sys.argv[1:])"
)


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _listed() -> list[str]:
    output = subprocess.run(  # noqa: S603 - the repository's own script
        [SCRIPT, "--list"], capture_output=True, text=True, check=True
    ).stdout
    return [line.split()[0] for line in output.splitlines()]


LISTED = _listed()


@dataclass
class Sandbox:
    """A checkout holding only scripts/ci.sh and its inputs, with every tool stubbed."""

    root: Path

    @property
    def log(self) -> Path:
        return self.root.parent / "log"

    def run(
        self, *arguments: str, fail: str = "", cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        # /bin/bash is bash 3.2 on macOS, the oldest one the script supports.
        return subprocess.run(  # noqa: S603 - the repository's own script with stub tools
            ["/bin/bash", self.root / "scripts/ci.sh", *arguments],
            cwd=cwd or self.root,
            env={
                "PATH": f"{self.root.parent / 'bin'}:/usr/bin:/bin",
                "HOME": str(self.root.parent),
                "LOG": str(self.log),
                "FAIL": fail,
                "QDASH_CHECK_PROFILE": "low",
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def events(self) -> list[str]:
        return self.log.read_text().splitlines()

    def commands(self) -> list[str]:
        return [
            line.removeprefix("start ").replace(f"{self.root}/", "")
            for line in self.events()
            if line.startswith("start ")
        ]


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    root = tmp_path / "checkout"
    for path in (
        "agent-runtime",
        "docs/oas",
        "ui",
        *(f"{package}/typescript/src" for package in ("clients", "sdks")),
        "scripts/codegen",
        "sdks/python/fern",
        "sdks/python/src/qdash/sdk/_generated",
        "sdks/typescript/fern",
        "sdks/typescript/scripts",
        "sdks/typescript/src/_generated",
        "examples/minimal-backend-plugin",
    ):
        (root / path).mkdir(parents=True)
    for path in (
        "bun.lock",
        "package.json",
        "uv.lock",
        "docs/oas/openapi.json",
        "scripts/generate_python_sdk.py",
        "sdks/typescript/scripts/generate.mjs",
        *(
            f"{package}/typescript/{name}"
            for package in ("clients", "sdks")
            for name in ("src/index.ts", "package.json", "tsconfig.json", "vite.config.ts")
        ),
    ):
        (root / path).write_text(path)
    for plugin in (ROOT / "plugins").iterdir():
        (root / "plugins" / plugin.name).mkdir(parents=True)
    for name in ("ci.sh", "check_resources.py", "dist_manifest.py"):
        shutil.copy(ROOT / "scripts" / name, root / "scripts")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("uv", "bun", "bunx", "node", "hadolint", "lefthook", "git", "stub"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    (bin_dir / "python3").write_text(PYTHON_STUB)
    (bin_dir / "python3").chmod(0o755)
    for name in ("check_betterleaks_version.sh", "scan_local_leaks.sh"):
        (root / "scripts" / name).write_text(STUB)
    return Sandbox(root)


def test_script_is_executable_and_lists_every_task_function() -> None:
    assert os.access(SCRIPT, os.X_OK)
    functions = re.findall(r"^task_(\w+)\(\)", SCRIPT.read_text(), re.MULTILINE)
    assert sorted(LISTED) == sorted(name.replace("_", "-") for name in functions)


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_lists_the_tasks(sandbox: Sandbox, flag: str) -> None:
    result = sandbox.run(flag)

    assert result.returncode == 0
    assert result.stdout.startswith("Usage: scripts/ci.sh")
    assert all(f"\n{name} " in result.stdout for name in LISTED)
    assert sandbox.commands() == []


@pytest.mark.parametrize(
    "arguments",
    [
        ["knip", "nope"],
        ["knip", "ci_ui"],
        ["knip", ""],
        ["--done", "knip", "knip"],
        ["--job", "", "knip"],
        [],
    ],
)
def test_invalid_arguments_run_nothing(sandbox: Sandbox, arguments: list[str]) -> None:
    result = sandbox.run(*arguments)

    assert result.returncode == 2
    assert result.stderr
    assert sandbox.commands() == []


@pytest.mark.parametrize(
    "value", ["build-bogus", "build-bogus check", "build-docs lint", "build-", "check", ""]
)
def test_done_accepts_only_a_build_task(sandbox: Sandbox, value: str) -> None:
    result = sandbox.run("--done", value, "lint")

    assert result.returncode == 2
    assert "--done needs a build task" in result.stderr
    assert sandbox.commands() == []


def test_done_skips_the_build_of_a_dependent(sandbox: Sandbox) -> None:
    assert sandbox.run("--done", "build-docs", "check-docs").returncode == 0
    assert sandbox.commands() == [
        "bun run docs:check",
        "bun run docs:lint",
        "bun run docs:typecheck",
    ]


@pytest.mark.parametrize(
    ("task", "commands"),
    [
        ("test-api", ["uv run pytest tests/qdash/api/ -v"]),
        ("test-sdk", ["uv run --package qdash-sdk pytest sdks/python/tests/ -v"]),
        ("test-ui", ["bun run test:run"]),
        ("knip-fix", ["bun run knip:fix"]),
        ("check-locks", ["uv lock --check"]),
        ("check-affected", ["python3 scripts/check_fast.py --push container"]),
        (
            "check-docs-mermaid",
            [
                "bun run docs:build",
                "bunx playwright install --only-shell chromium",
                "bun run docs:check-mermaid",
            ],
        ),
        (
            "update-plugin-sdk-api-baseline",
            ["uv run python scripts/check_plugin_sdk_api.py --update-baseline"],
        ),
    ],
)
def test_developer_tasks_run_their_commands(
    sandbox: Sandbox, task: str, commands: list[str]
) -> None:
    assert sandbox.run(task).returncode == 0
    assert sandbox.commands() == commands


@pytest.mark.parametrize(
    ("task", "flags"),
    [
        ("test", "-p no:xdist -v"),
        ("test-fast", "-p no:xdist -v -x --tb=short"),
        ("test-parallel", "-v -n auto --dist loadgroup"),
        ("test-coverage", "--cov-report=term --cov-report=html"),
    ],
)
def test_python_suites_cover_every_workspace_package(
    sandbox: Sandbox, task: str, flags: str
) -> None:
    assert sandbox.run(task, QDASH_PYTEST_WORKERS="1").returncode == 0
    [command] = sandbox.commands()
    assert command.startswith("uv run pytest tests/ clients/python/tests/ sdks/python/tests/ ")
    assert " plugins/qdash-slack/tests/ " in command
    assert command.endswith(flags)


def test_check_affected_forwards_its_arguments(sandbox: Sandbox) -> None:
    planned = "python3 scripts/check_fast.py --push container --dry-run"

    assert sandbox.run("check-affected", "--dry-run").returncode == 0
    assert sandbox.commands() == [planned]
    assert sandbox.run("knip", "check-affected", "--dry-run").returncode == 0
    assert sandbox.commands() == ["bun run knip", planned]
    # Only check-affected takes arguments.
    assert sandbox.run("knip", "--dry-run").returncode == 2
    assert sandbox.commands() == []


def test_tasks_run_in_order_from_any_directory_and_stop_at_a_failure(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    result = sandbox.run("knip", "lint-ts", "ci-ui-build", fail="fmt:ts", cwd=tmp_path)

    assert result.returncode == 7
    assert sandbox.commands() == ["bun run knip", "bun run fmt:ts"]


def test_dependents_share_one_build_and_later_runs_reuse_it(sandbox: Sandbox) -> None:
    tasks = ("build-client-ts", "test-client-ts", "ci-pi-packages", "ci-agent-runtime")
    builds = {"bun run build:client", "bun run build:sdk"}

    assert sandbox.run(*tasks).returncode == 0
    commands = sandbox.commands()
    assert {command for command in commands if command in builds} == builds
    assert len([command for command in commands if command in builds]) == 2
    assert "bun scripts/run-tests.mjs --workers=1" in commands

    assert sandbox.run(*tasks).returncode == 0
    assert builds.isdisjoint(sandbox.commands())


def test_a_build_reruns_after_a_source_or_output_change(sandbox: Sandbox) -> None:
    def builds(*flags: str) -> list[str]:
        assert sandbox.run(*flags, "build-client-ts").returncode == 0
        return sorted(sandbox.commands())

    assert builds() == ["bun run build:client", "bun run build:sdk"]
    assert builds() == []
    (sandbox.root / "clients/typescript/src/index.ts").write_text("changed")
    assert builds() == ["bun run build:client"]
    (sandbox.root / "sdks/typescript/dist/index.js").unlink()
    assert builds() == ["bun run build:sdk"]
    assert builds("--force") == ["bun run build:client", "bun run build:sdk"]


def test_a_generation_check_is_remembered_only_after_it_passes(sandbox: Sandbox) -> None:
    command = "uv run python scripts/generate_python_sdk.py --check"

    assert sandbox.run("check-python-sdk-generated", fail="generate_python_sdk").returncode == 7
    assert sandbox.run("check-python-sdk-generated").returncode == 0
    assert sandbox.commands() == [command]
    assert sandbox.run("check-python-sdk-generated").returncode == 0
    assert sandbox.commands() == []
    assert sandbox.run("--force", "check-python-sdk-generated").returncode == 0
    assert sandbox.commands() == [command]


def test_check_runs_the_guard_then_fixes_then_lanes_then_the_leak_scan(sandbox: Sandbox) -> None:
    result = sandbox.run("check", QDASH_VITEST_WORKERS="3")

    assert result.returncode == 0, result.stdout + result.stderr
    commands = sandbox.commands()
    assert commands[0] == "check_betterleaks_version.sh "
    assert commands[1:7] == [
        "uv run ruff check --fix --quiet .",
        "uv run ruff format --quiet .",
        "bun run fmt",
        "bun run lint:fix",
        "bun run fmt:ts",
        "bun run lint:ts:fix",
    ]
    assert commands[-1] == "scan_local_leaks.sh "
    lanes = commands[7:-1]
    # The sync precedes every other uv command, so the parallel ones do not race on it.
    assert next(c for c in lanes if c.startswith("uv ")) == "uv run --all-packages python -c "
    for expected in (
        "python3 scripts/generate_deploy_bundle.py --check",
        "uv run ruff check .",
        "uv run python scripts/generate_python_sdk.py --check",
        "node sdks/typescript/scripts/generate.mjs --check",
        "bun run lint:ts",
        "bun run test:run --maxWorkers=3",
        "bun run knip",
        "node ../.github/scripts/audit-exceptions.mjs -- bunx bun@1.4.0 audit",
        "bun run build:client",
    ):
        assert lanes.count(expected) == 1, expected
    assert any(c.startswith("uv run pytest tests/ ") and "no:cov" in c for c in lanes)
    assert any(c.startswith("git ls-files -z -- Dockerfile") for c in lanes)
    assert not any("check_bun_deps.py" in c for c in commands)


def test_check_hints_at_stale_deps_after_a_failure_but_not_for_the_guard(sandbox: Sandbox) -> None:
    result = sandbox.run("check", fail="ruff check --fix")
    assert result.returncode == 7
    assert sandbox.commands()[1:] == [
        "uv run ruff check --fix --quiet .",
        "python3 scripts/check_bun_deps.py --hint-only",
    ]

    assert sandbox.run("check", fail="check_betterleaks_version").returncode == 7
    assert sandbox.commands() == ["check_betterleaks_version.sh "]


@pytest.mark.parametrize("concurrency", ["0", "1", "2"])
def test_lanes_finish_after_a_failure_and_report_it(sandbox: Sandbox, concurrency: str) -> None:
    result = sandbox.run("check-lanes", fail="typecheck", QDASH_CHECK_CONCURRENCY=concurrency)

    assert result.returncode == 7
    assert result.stderr.splitlines()[-1] == "Failed checks: ci-ui-static"
    assert "==> [ci-ui-static] failed (exit 7)" in result.stdout
    assert "==> [check-test-python] passed" in result.stdout
    commands = sandbox.commands()
    assert "bun run lint" not in commands, "a failed job stops at its first failure"
    assert "bun run check" in commands


def test_a_failed_prerequisite_skips_the_rest_of_its_lane_only(sandbox: Sandbox) -> None:
    result = sandbox.run("check-lanes", fail="build:client")

    assert result.returncode == 7
    commands = sandbox.commands()
    assert "bun run lint:ts" not in commands
    assert "bun run knip" in commands
    assert "uv run ruff check ." in commands


def _most_at_once(events: list[str]) -> int:
    running = most = 0
    for event in events:
        running += 1 if event.startswith("start ") else -1
        most = max(most, running)
    return most


@pytest.mark.parametrize("limit", [1, 2])
def test_lanes_respect_the_concurrency_limit(sandbox: Sandbox, limit: int) -> None:
    result = sandbox.run("check-lanes", QDASH_CHECK_CONCURRENCY=str(limit), DELAY="0.05")

    assert result.returncode == 0, result.stdout + result.stderr
    # lint-dockerfiles is a pipeline, whose two commands may overlap within their one slot.
    events = [
        event
        for event in sandbox.events()
        if event.startswith(("start ", "end ")) and "git ls-files" not in event
    ]
    assert _most_at_once(events) == limit


def test_a_huge_concurrency_does_not_fill_the_slot_pipe(sandbox: Sandbox) -> None:
    # sandbox.run times out when the lanes never start.
    result = sandbox.run("check-lanes", QDASH_CHECK_CONCURRENCY="100000", DELAY="0.05")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _most_at_once(sandbox.events()) > 2


def test_lane_output_is_grouped_by_job(sandbox: Sandbox) -> None:
    result = sandbox.run("check-lanes", QDASH_CHECK_CONCURRENCY="0", DELAY="0.05")

    lines = result.stdout.splitlines()
    start = lines.index("==> [ci-ts-lint] passed")
    assert lines[start + 1 : start + 5] == [
        "==> bun run fmt:ts:check",
        "output of bun run fmt:ts:check",
        "==> bun run lint:ts",
        "output of bun run lint:ts",
    ]


def test_jobs_do_not_inherit_ignored_signals(sandbox: Sandbox) -> None:
    probe = "import signal; print('SIGINT', signal.getsignal(signal.SIGINT) != signal.SIG_IGN)"
    for name in ("uv", "bun", "node"):
        (sandbox.root.parent / "bin" / name).write_text(
            f'#!/bin/sh\nexec "{sys.executable}" -c "{probe}"\n'
        )

    for task in ("check-lanes", "ci-ui"):
        output = sandbox.run(task).stdout
        assert "SIGINT True" in output
        assert "SIGINT False" not in output


@pytest.fixture
def start(sandbox: Sandbox, tmp_path: Path) -> Iterator[Callable[[str], subprocess.Popen[bytes]]]:
    """Start a task whose tools run for a minute, in a process group of its own."""
    sandbox.log.touch()
    (tmp_path / "tmp").mkdir()
    processes = []

    def start(task: str) -> subprocess.Popen[bytes]:
        process = subprocess.Popen(  # noqa: S603 - the repository's own script with stub tools
            # A shell cannot trap a signal that is ignored when it starts, as nohup or a CI runner
            # may.
            [sys.executable, "-c", RESTORE_SIGNALS, "/bin/bash", "scripts/ci.sh", task],
            cwd=sandbox.root,
            env={
                "PATH": f"{sandbox.root.parent / 'bin'}:/usr/bin:/bin",
                "LOG": str(sandbox.log),
                "TMPDIR": str(tmp_path / "tmp"),
                "DELAY": "60",
                "QDASH_CHECK_CONCURRENCY": "0",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            process_group=0,
        )
        processes.append(process)
        return process

    yield start
    for process in processes:
        for pid in _group(process.pid):
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        process.wait()


@pytest.mark.parametrize(
    ("sent", "status"), [(signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
@pytest.mark.parametrize(("task", "commands"), [("check-lanes", 5), ("ci-ui", 2), ("knip", 1)])
def test_a_signal_stops_the_jobs_but_no_sibling(
    sandbox: Sandbox,
    tmp_path: Path,
    start: Callable[[str], subprocess.Popen[bytes]],
    task: str,
    commands: int,
    sent: signal.Signals,
    status: int,
) -> None:
    process = start(task)
    with subprocess.Popen(["/bin/sleep", "60"], process_group=process.pid) as sibling:
        try:
            _wait_until(lambda: len(sandbox.commands()) >= commands)
            process.send_signal(sent)

            assert process.wait(timeout=30) == status
            _wait_until(lambda: _group(process.pid) == {sibling.pid})
            assert sibling.poll() is None
            assert list((tmp_path / "tmp").iterdir()) == []
        finally:
            sibling.kill()


def test_ctrl_c_stops_every_job(
    sandbox: Sandbox, tmp_path: Path, start: Callable[[str], subprocess.Popen[bytes]]
) -> None:
    # A stub that forks could die of Ctrl-C itself and orphan the child it was just starting.
    for name in ("uv", "bun", "node", "git"):
        (sandbox.root.parent / "bin" / name).write_text(
            '#!/bin/sh\necho "start $*" >>"$LOG"\nexec /bin/sleep 60\n'
        )
    process = start("check-lanes")
    _wait_until(lambda: len(sandbox.commands()) >= 5)
    # A terminal signals the whole process group of its foreground command.
    os.killpg(process.pid, signal.SIGINT)

    assert process.wait(timeout=30) == 130
    _wait_until(lambda: not _group(process.pid))
    assert list((tmp_path / "tmp").iterdir()) == []


def _family(cleanup: float) -> str:
    """A tool that starts a copy of itself; each takes `cleanup` seconds to end after SIGTERM."""
    return f"""#!/bin/sh
name=child
trap 'echo "stopping $name" >>"$LOG"; /bin/sleep {cleanup}; echo "end $name" >>"$LOG"; exit' TERM
if [ "$1" != child ]; then
  name=parent
  "$0" child &
fi
echo "start $name" >>"$LOG"
while :; do /bin/sleep 0.05; done
"""


# Each generation has five seconds to clean up, however long its children took.
@pytest.mark.parametrize("cleanup", [0.5, 3])
def test_a_process_is_stopped_only_after_its_children_ended(
    sandbox: Sandbox, start: Callable[[str], subprocess.Popen[bytes]], cleanup: float
) -> None:
    # macOS may hang up the whole group, siblings included, when an orphan ends while other
    # members are paused. It does so only in the session of launchd, so this checks the order.
    (sandbox.root.parent / "bin/bun").write_text(_family(cleanup))
    process = start("knip")
    _wait_until(lambda: len(sandbox.commands()) >= 2)
    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=30) == 143
    assert [event for event in sandbox.events() if event.startswith("end ")] == [
        "end child",
        "end parent",
    ]


def test_a_hangup_of_the_group_does_not_interrupt_the_stop(
    sandbox: Sandbox, tmp_path: Path, start: Callable[[str], subprocess.Popen[bytes]]
) -> None:
    (sandbox.root.parent / "bin/bun").write_text(_family(0.5))
    process = start("knip")
    _wait_until(lambda: len(sandbox.commands()) >= 2)
    process.send_signal(signal.SIGTERM)
    _wait_until(lambda: "stopping child" in sandbox.events())
    os.killpg(process.pid, signal.SIGHUP)

    assert process.wait(timeout=30) == 143
    _wait_until(lambda: not _group(process.pid))
    assert list((tmp_path / "tmp").iterdir()) == []


def _group(group: int) -> set[int]:
    """The running processes of a process group."""
    rows = []
    if Path("/proc/self/stat").exists():
        # The DevContainer has no ps.
        for path in Path("/proc").glob("[0-9]*/stat"):
            with suppress(OSError):
                state, _, pgid = path.read_text().rpartition(")")[2].split()[:3]
                rows.append((pgid, path.parent.name, state))
    else:
        listing = subprocess.run(
            ["/bin/ps", "-A", "-o", "pgid=,pid=,stat="], capture_output=True, text=True, check=True
        ).stdout
        rows = [tuple(line.split()) for line in listing.splitlines()]
    return {int(pid) for pgid, pid, stat in rows if int(pgid) == group and stat[0] != "Z"}


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_check_fast_and_the_ci_plan_name_only_listed_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cf = _load("check_fast")
    monkeypatch.setattr(cf, "_xdist_args", list)
    areas = {*cf.FRONTEND_SOURCES, "ui", "docs", "core"}
    steps = [
        *cf.affected_plan(areas).steps,
        *cf.build_plan([prefix for prefix, _ in cf.PACKAGE_TASKS], lambda _: False, list).steps,
    ]
    names = {name for step in steps if step.command[0] == cf.CI for name in step.command[1:]}
    names.update(_load("ci_test_plan").outputs(None)["tasks"].split())

    assert {"scan-leaks-local", "ci-typecheck", "ci-ui", "check-docs", "ci-pi-packages"} <= names
    assert names <= set(LISTED)


def test_mise_tasks_call_the_script_task_of_their_own_name() -> None:
    called = {
        name: re.findall(r"\./scripts/ci\.sh (?:--done \S+ )?(\S+)", task["run"])
        for name, task in MISE_TASKS.items()
    }

    assert {name for names in called.values() for name in names} <= set(LISTED)
    renamed = {"setup": ["setup-core"], "check-full": ["check"]}
    # check-affected is the DevContainer's variant of the mise task check.
    assert MISE_TASKS["check"]["run"] == "python3 scripts/check_fast.py --push host"
    for name in (set(LISTED) & set(MISE_TASKS)) - {"check"}:
        done = "".join(f"--done {build} " for build in MISE_TASKS[name].get("depends", []))
        assert MISE_TASKS[name]["run"] == f"./scripts/ci.sh {done}{name}", name
    for name, tasks in renamed.items():
        assert called[name] == tasks


def test_mise_tasks_that_read_a_build_share_it() -> None:
    """Tasks started together, as in `mise run a ::: b`, must not write one directory at once."""
    depends = {name: task["depends"] for name, task in MISE_TASKS.items() if "depends" in task}
    assert depends == {
        **dict.fromkeys(("check-docs", "check-docs-links", "check-docs-mermaid"), ["build-docs"]),
        **dict.fromkeys(
            (
                "build-agent-runtime-binary",
                "build-mcp-binary",
                "ci-agent-runtime",
                "ci-pi-packages",
                "pi-local",
                "validate-agent-fake-loop",
            ),
            ["build-client-ts"],
        ),
    }
    # The full check builds inside its lock.
    assert MISE_TASKS["check-full"]["lock"]


def test_ci_workflows_run_the_script() -> None:
    names = []
    for workflow in ("backend-ci.yml", "frontend-ci.yml"):
        config = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
        for job in config["jobs"].values():
            for step in job.get("steps", []):
                names += re.findall(r"\./scripts/ci\.sh ([a-z-]+)", step.get("run", ""))
        # PyYAML reads the key `on` as true.
        for event in ("push", "pull_request"):
            assert "scripts/ci.sh" in config[True][event]["paths"], (workflow, event)
    assert sorted(names) == ["ci-lint", "ci-typecheck", "ci-ui-build", "knip"]


def test_the_script_does_not_call_mise() -> None:
    """mise tasks call the script, so calling them back could recurse."""
    code = [line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    pattern = re.compile(r"^\s*(?:run |run_in \S+ )?mise\s")
    assert [line for line in code if pattern.search(line)] == []
