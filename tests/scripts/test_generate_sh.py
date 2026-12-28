"""scripts/generate.sh runs the generators whose output is committed."""

import os
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/generate.sh"
LISTED = [
    line.split()[0]
    for line in subprocess.run(  # noqa: S603 - the repository's own script
        [SCRIPT, "--list"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
]
# Logs its directory and command line, then fails when the latter contains $FAIL.
STUB = """#!/bin/sh
line="$(basename "$0") $*"
echo "$(basename "$PWD"): $line" >>"$LOG"
case "$line" in *"import app"*) echo '{"openapi": "new"}' ;; esac
if [ -n "$FAIL" ]; then
  case "$line" in *"$FAIL"*) exit 7 ;; esac
fi
"""
PLUGIN_CATALOG = "checkout: uv run scripts/generate_plugin_catalog.py"
TASK_CATALOG = "checkout: uv run --all-packages scripts/generate_task_catalog.py"
TRIAGE_CONTRACT = "checkout: uv run python scripts/generate_triage_report_contract.py"
OPENAPI = "checkout: uv run python -c "
PYTHON_SCHEMA = "checkout: uv run python scripts/generate_python_client_models.py"
PYTHON_SDK = "checkout: uv run python scripts/generate_python_sdk.py"
TYPESCRIPT_SDK = "checkout: node sdks/typescript/scripts/generate.mjs"
UI_CLIENT = "ui: bun run generate:api"
CLIENT_TS = "typescript: bun run generate"
DEPLOY_BUNDLE = "checkout: python3 scripts/generate_deploy_bundle.py --sync-deploy"

Run = Callable[..., tuple[subprocess.CompletedProcess[str], list[str]]]


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    for path in ("clients/typescript", "docs/oas", "scripts", "ui"):
        (root / path).mkdir(parents=True)
    (root / "docs/oas/openapi.json").write_text("old\n")
    shutil.copy(SCRIPT, root / "scripts")
    return root


@pytest.fixture
def run(tmp_path: Path, checkout: Path) -> Run:
    """Run the script with every tool stubbed; return the result and the commands it ran."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("uv", "bun", "node", "python3"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "log"

    def run(
        *arguments: str, fail: str = ""
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        log.write_text("")
        # /bin/bash is bash 3.2 on macOS, the oldest one the script supports.
        result = subprocess.run(  # noqa: S603 - the repository's own script with stub tools
            ["/bin/bash", checkout / "scripts/generate.sh", *arguments],
            cwd=tmp_path,
            env={
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "LOG": str(log),
                "FAIL": fail,
            },
            capture_output=True,
            text=True,
            check=False,
        )
        # The program after -c spans several lines.
        commands = [line for line in log.read_text().splitlines() if re.match(r"\w+: ", line)]
        return result, commands

    return run


def test_script_is_executable_and_lists_every_task_function() -> None:
    assert os.access(SCRIPT, os.X_OK)
    functions = re.findall(r"^task_(\w+)\(\)", SCRIPT.read_text(), re.MULTILINE)
    assert sorted(LISTED) == sorted(name.replace("_", "-") for name in functions)


def test_mise_exposes_every_task_under_the_same_name() -> None:
    tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
    exposed = {name: task["run"] for name, task in tasks.items() if "generate.sh" in task["run"]}
    assert exposed == {name: f"./scripts/generate.sh {name}" for name in LISTED}


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_lists_the_tasks(run: Run, flag: str) -> None:
    result, commands = run("generate-python-sdk", flag)

    assert result.returncode == 0
    assert result.stdout.startswith("Usage: scripts/generate.sh")
    assert all(f"\n{name} " in result.stdout for name in LISTED)
    assert commands == []


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        [""],
        ["nope"],
        ["generate-ui-client", "nope"],
        ["generate_ui_client"],
        ["--check"],
    ],
)
def test_invalid_arguments_run_nothing(run: Run, arguments: list[str]) -> None:
    result, commands = run(*arguments)

    assert result.returncode == 2
    assert ("unknown task" if arguments else "Usage: ") in result.stderr
    assert commands == []


@pytest.mark.parametrize(
    ("task", "command"),
    [
        ("generate-plugin-catalog", PLUGIN_CATALOG),
        ("generate-task-catalog", TASK_CATALOG),
        ("generate-triage-report-contract", TRIAGE_CONTRACT),
        ("generate-openapi", OPENAPI),
        ("generate-python-schema", PYTHON_SCHEMA),
        ("generate-python-sdk", PYTHON_SDK),
        ("generate-typescript-sdk", TYPESCRIPT_SDK),
        ("generate-ui-client", UI_CLIENT),
        ("generate-client-ts", CLIENT_TS),
        ("generate-deploy-bundle", DEPLOY_BUNDLE),
    ],
)
def test_a_task_runs_its_generator(run: Run, task: str, command: str) -> None:
    result, commands = run(task)

    assert result.returncode == 0, result.stderr
    assert commands == [command]


def test_generate_writes_the_openapi_document_before_its_readers(run: Run, checkout: Path) -> None:
    result, commands = run("generate")

    assert result.returncode == 0, result.stderr
    assert commands == [
        PLUGIN_CATALOG,
        TASK_CATALOG,
        TRIAGE_CONTRACT,
        OPENAPI,
        PYTHON_SCHEMA,
        PYTHON_SDK,
        TYPESCRIPT_SDK,
        UI_CLIENT,
        CLIENT_TS,
        "ui: bun run fmt",
        "ui: bun run lint:fix",
    ]
    document = checkout / "docs/oas/openapi.json"
    assert document.read_text() == '{"openapi": "new"}\n'
    assert document.stat().st_mode & 0o777 == 0o644
    assert list(document.parent.iterdir()) == [document]


def test_a_failed_export_keeps_the_document_and_stops(run: Run, checkout: Path) -> None:
    # The stub prints part of a document before it fails.
    result, commands = run("generate-openapi", "generate-python-schema", fail="import app")

    assert result.returncode == 7
    assert commands == [OPENAPI]
    document = checkout / "docs/oas/openapi.json"
    assert document.read_text() == "old\n"
    assert list(document.parent.iterdir()) == [document]


def test_a_failed_replacement_keeps_the_document(run: Run, checkout: Path, tmp_path: Path) -> None:
    (tmp_path / "bin/mv").write_text("#!/bin/sh\nexit 9\n")
    (tmp_path / "bin/mv").chmod(0o755)
    result, _ = run("generate-openapi")

    assert result.returncode == 9
    document = checkout / "docs/oas/openapi.json"
    assert document.read_text() == "old\n"
    assert list(document.parent.iterdir()) == [document]


def test_the_script_does_not_call_mise() -> None:
    """mise tasks call the script, so calling them back could recurse."""
    code = [line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not any(re.search(r"\bmise (run|exec|x|r)\b", line) for line in code)
