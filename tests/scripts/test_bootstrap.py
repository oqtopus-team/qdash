"""Check the host bootstrap without trusting a checkout or installing packages."""

import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_missing_mise(tmp_path: Path) -> None:
    result = subprocess.run(
        ["/bin/bash", "scripts/bootstrap.sh"],
        cwd=ROOT,
        env={"PATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 127
    assert "Install mise" in result.stderr


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_runs_nothing(tmp_path: Path, flag: str) -> None:
    # Only the interpreter's directories: the help must not need mise.
    result = subprocess.run(
        ["/bin/bash", "scripts/bootstrap.sh", "--core", flag],
        cwd=ROOT,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.startswith("Usage: ./scripts/bootstrap.sh [--core]")
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("arguments", "install_status", "setup"),
    [([], 0, "setup-plugins"), (["--core"], 0, "setup-core"), ([], 42, None), (["--core"], 42, None)],
)
def test_bootstrap(
    tmp_path: Path, arguments: list[str], install_status: int, setup: str | None
) -> None:
    mise = tmp_path / "mise"
    mise.write_text(
        "#!/bin/sh\n"
        'echo "$PWD|$MISE_IGNORED_CONFIG_PATHS|$*" >> "$LOG"\n'
        'if [ "$1" = install ]; then exit "$STATUS"; fi\n'
    )
    mise.chmod(0o755)
    log = tmp_path / "calls"
    result = subprocess.run(
        ["./scripts/bootstrap.sh", *arguments],
        cwd=ROOT,
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "MISE_IGNORED_CONFIG_PATHS": "/existing",
            "LOG": str(log),
            "STATUS": str(install_status),
        },
        check=False,
    )
    assert result.returncode == install_status
    commands = ["trust mise.toml", "install --locked"]
    if setup is not None:
        commands.append(f"exec -- ./scripts/ci.sh {setup}")
    assert log.read_text().splitlines() == [
        f"{ROOT}|/existing:{tmp_path}/.config/mise|{command}" for command in commands
    ]


@pytest.mark.parametrize("arguments", [["--cor"], ["--core", "extra"], [""]])
def test_unknown_arguments_run_nothing(tmp_path: Path, arguments: list[str]) -> None:
    log = tmp_path / "calls"
    mise = tmp_path / "mise"
    mise.write_text('#!/bin/sh\necho "$*" >> "$LOG"\n')
    mise.chmod(0o755)
    result = subprocess.run(
        ["./scripts/bootstrap.sh", *arguments],
        cwd=ROOT,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), "LOG": str(log)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert f"unknown argument: {arguments[-1]}\n" in result.stderr
    assert not log.exists()


def test_sync_task_runs_bootstrap() -> None:
    sync = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]["sync"]
    assert sync["run"] == "./scripts/bootstrap.sh"
    assert sync["description"].strip()
