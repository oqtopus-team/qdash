"""cli/install.sh, run against a fake uv that records its arguments."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).resolve().parents[1] / "install.sh"


def _install(tmp_path: Path, source: str | None, version: str | None) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "uv.log"
    fake_uv = bin_dir / "uv"
    fake_uv.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n')
    fake_uv.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    if source is not None:
        env["QDASH_CLI_SOURCE"] = source
    if version is not None:
        env["QDASH_CLI_VERSION"] = version
    sh = shutil.which("sh")
    assert sh is not None
    completed = subprocess.run(  # noqa: S603
        [sh, str(INSTALL_SH)], env=env, capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr
    return [line for line in log.read_text().splitlines() if line.startswith("tool install")]


@pytest.mark.parametrize(
    ("source", "version", "expected"),
    [
        (None, None, "qdash-cli"),
        (None, "0.1.0", "qdash-cli==0.1.0"),
        ("qdash.cli", "0.1.0", "qdash.cli==0.1.0"),
        ("qdash_cli", "0.2.0", "qdash_cli==0.2.0"),
        ("./cli", "0.1.0", "./cli"),
        ("/opt/qdash/cli", "0.1.0", "/opt/qdash/cli"),
        (".hidden", "0.1.0", ".hidden"),
        (
            "git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli",
            "0.1.0",
            "git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli",
        ),
    ],
)
def test_install_pins_only_distribution_names(tmp_path, source, version, expected):
    assert _install(tmp_path, source, version) == [f"tool install --upgrade {expected}"]
