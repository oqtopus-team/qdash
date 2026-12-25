"""Exercise the Betterleaks version guard with a fake scanner on PATH."""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "scripts/check_betterleaks_version.sh"
GIT = shutil.which("git") or "/usr/bin/git"
BASH = shutil.which("bash") or "/bin/bash"
WRONG_VERSION = "0.0.1"


def pinned_version() -> str:
    tools = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]
    version = tools["github:betterleaks/betterleaks"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), "mise.toml must pin betterleaks exactly"
    return cast("str", version)


def path_without_betterleaks() -> str:
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(d for d in dirs if d and not (Path(d) / "betterleaks").exists())


@pytest.fixture
def fake_bin(tmp_path: Path) -> Path:
    """Install a fake betterleaks that logs each call and prints $FAKE_VERSION_OUTPUT."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "betterleaks"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$*" >>"$FAKE_BETTERLEAKS_LOG"\n'
        'printf "%s\\n" "$FAKE_VERSION_OUTPUT"\n'
        'exit "${FAKE_VERSION_STATUS:-0}"\n'
    )
    fake.chmod(0o755)
    return bin_dir


def run(
    script: Path,
    tmp_path: Path,
    bin_dir: Path | None,
    output: str = "",
    status: int = 0,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    path = path_without_betterleaks()
    if bin_dir is not None:
        path = f"{bin_dir}{os.pathsep}{path}"
    env = {
        **os.environ,
        "PATH": path,
        "FAKE_BETTERLEAKS_LOG": str(tmp_path / "calls.log"),
        "FAKE_VERSION_OUTPUT": output,
        "FAKE_VERSION_STATUS": str(status),
        "LEAKS_BASE": "HEAD",
    }
    return subprocess.run(  # noqa: S603 - execute the repository helper in a test fixture
        [BASH, str(script)],
        cwd=cwd or ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("template", ["{v}", "betterleaks version {v}", "v{v}"])
def test_accepts_pinned_version(tmp_path: Path, fake_bin: Path, template: str) -> None:
    result = run(GUARD, tmp_path, fake_bin, template.format(v=pinned_version()))
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == ["version"]


def test_rejects_other_version_with_expected_actual_and_fix(tmp_path: Path, fake_bin: Path) -> None:
    result = run(GUARD, tmp_path, fake_bin, f"betterleaks version {WRONG_VERSION}")
    assert result.returncode == 1
    assert f"expected betterleaks {pinned_version()}" in result.stderr
    assert f"actual: {WRONG_VERSION}" in result.stderr
    assert "mise run check" in result.stderr
    assert "nix develop -c task check" in result.stderr


def test_rejects_missing_scanner(tmp_path: Path) -> None:
    result = run(GUARD, tmp_path, None)
    assert result.returncode == 1
    assert "actual: not installed" in result.stderr
    assert "nix develop -c task check" in result.stderr


@pytest.mark.parametrize(("output", "status"), [("dev", 0), (pinned_version(), 2)])
def test_rejects_unreadable_version(
    tmp_path: Path, fake_bin: Path, output: str, status: int
) -> None:
    result = run(GUARD, tmp_path, fake_bin, output, status)
    assert result.returncode == 1
    assert f"expected betterleaks {pinned_version()}" in result.stderr
    assert "nix develop -c task check" in result.stderr


def guard_in_tree(tmp_path: Path, mise_toml: str) -> Path:
    """Copy the guard into a scratch tree whose mise.toml has the given contents."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    (tree / "mise.toml").write_text(mise_toml)
    guard = tree / "scripts/check_betterleaks_version.sh"
    shutil.copy(GUARD, guard)
    return guard


@pytest.mark.parametrize(
    "mise_toml",
    [
        '[tools]\n"github:betterleaks/betterleaks" = "latest"\n',
        '[tools]\nbetterleaks = "1"\n',
        '[tools]\n# betterleaks = "9.8.7"\n',
        '[tools]\nbetterleaks = { version = "9.8.7" }\n',
        # The key outside [tools] does not count, wherever that table sits.
        '[env]\nbetterleaks = "9.8.7"\n\n[tools]\npython = "3.11.14"\n',
        '[tools]\npython = "3.11.14"\n\n[env]\nbetterleaks = "9.8.7"\n',
        '[tools.betterleaks]\nversion = "9.8.7"\n',
        'betterleaks = "9.8.7"\n',
        # Two keys for the one tool are ambiguous, even when they agree.
        '[tools]\nbetterleaks = "9.8.7"\n"github:betterleaks/betterleaks" = "1.3.1"\n',
        '[tools]\nbetterleaks = "9.8.7"\n"aqua:betterleaks/betterleaks" = "9.8.7"\n',
        '[tools]\n"npm:betterleaks/betterleaks" = "9.8.7"\n',
        "[tools]\nbetterleaks = 9.8\n",
        'tools = "betterleaks"\n',
        '[tools]\nbetterleaks = "9.8.7\n',
    ],
)
def test_rejects_mise_toml_without_exact_tools_pin(
    tmp_path: Path, fake_bin: Path, mise_toml: str
) -> None:
    result = run(guard_in_tree(tmp_path, mise_toml), tmp_path, fake_bin, "9.8.7")
    assert result.returncode == 1
    assert "cannot read an exact betterleaks" in result.stderr
    assert calls(tmp_path) == []


@pytest.mark.parametrize(
    "line",
    [
        'betterleaks = "{v}"',
        '"github:betterleaks/betterleaks" = "{v}"',
        'betterleaks = "v{v}"',
        'betterleaks = "{v}"  # pinned for the leak scans',
        '  "github:betterleaks/betterleaks"="{v}"#no spaces',
        '"aqua:betterleaks/betterleaks" = "{v}"',
    ],
)
def test_reads_each_tools_pin_form(tmp_path: Path, fake_bin: Path, line: str) -> None:
    mise_toml = f"[tools]\n{line.format(v='9.8.7')}\n"
    result = run(guard_in_tree(tmp_path, mise_toml), tmp_path, fake_bin, "9.8.7")
    assert result.returncode == 0, result.stderr


def test_ignores_spoofed_pins_outside_tools(tmp_path: Path, fake_bin: Path) -> None:
    mise_toml = (
        '[env]\nbetterleaks = "1.0.0"\n\n'
        '[tools]  # toolchain\n"github:betterleaks/betterleaks" = "9.8.7"\n\n'
        '[tasks.scan]\nbetterleaks = "2.0.0"\n'
    )
    guard = guard_in_tree(tmp_path, mise_toml)
    assert run(guard, tmp_path, fake_bin, "9.8.7").returncode == 0
    spoofed = run(guard, tmp_path, fake_bin, "1.0.0")
    assert spoofed.returncode == 1
    assert "expected betterleaks 9.8.7, actual: 1.0.0" in spoofed.stderr


@pytest.mark.parametrize("name", ["scan_staged_leaks.sh", "scan_local_leaks.sh"])
def test_scans_stop_before_scanning_on_wrong_version(
    tmp_path: Path, fake_bin: Path, name: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.check_call([GIT, "init", "-q", str(repo)])  # noqa: S603
    (repo / "staged.txt").write_text("content\n")
    subprocess.check_call([GIT, "-C", str(repo), "add", "staged.txt"])  # noqa: S603
    result = run(ROOT / "scripts" / name, tmp_path, fake_bin, WRONG_VERSION, cwd=repo)
    assert result.returncode == 1
    assert f"actual: {WRONG_VERSION}" in result.stderr
    # Only the version probe ran; no dir or git scan was attempted.
    assert calls(tmp_path) == ["version"]


def test_ignores_a_tools_table_inside_a_multiline_string(tmp_path: Path, fake_bin: Path) -> None:
    mise_toml = (
        "[env]\n"
        "EXAMPLE = '''\n"
        "[tools]\n"
        'betterleaks = "9.8.7"\n'
        "'''\n"
        "[tools]\n"
        '"github:betterleaks/betterleaks" = "1.3.1"\n'
    )
    guard = guard_in_tree(tmp_path, mise_toml)
    assert run(guard, tmp_path, fake_bin, "1.3.1").returncode == 0
    spoofed = run(guard, tmp_path, fake_bin, "9.8.7")
    assert spoofed.returncode == 1
    assert "expected betterleaks 1.3.1, actual: 9.8.7" in spoofed.stderr


def test_missing_mise_toml_fails_closed(tmp_path: Path, fake_bin: Path) -> None:
    guard = guard_in_tree(tmp_path, "")
    (guard.parent.parent / "mise.toml").unlink()
    result = run(guard, tmp_path, fake_bin, "9.8.7")
    assert result.returncode == 1
    assert "cannot read an exact betterleaks" in result.stderr
    assert calls(tmp_path) == []
