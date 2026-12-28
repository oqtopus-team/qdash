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


@pytest.mark.parametrize("install_status", [0, 42])
def test_bootstrap(tmp_path: Path, install_status: int) -> None:
    mise = tmp_path / "mise"
    mise.write_text(
        "#!/bin/sh\n"
        'echo "$PWD|$MISE_IGNORED_CONFIG_PATHS|$*" >> "$LOG"\n'
        'if [ "$1" = install ]; then exit "$STATUS"; fi\n'
    )
    mise.chmod(0o755)
    log = tmp_path / "calls"
    result = subprocess.run(
        ["./scripts/bootstrap.sh"],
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
    if install_status == 0:
        commands.append("run setup-plugins")
    assert log.read_text().splitlines() == [
        f"{ROOT}|/existing:{tmp_path}/.config/mise|{command}" for command in commands
    ]


def test_sync_task_runs_bootstrap() -> None:
    sync = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]["sync"]
    assert sync["run"] == "./scripts/bootstrap.sh"
    assert sync["description"].strip()
