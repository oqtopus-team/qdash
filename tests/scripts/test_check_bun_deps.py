"""check_bun_deps names Bun packages whose installed version differs from the lockfile."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/check_bun_deps.py"
# scripts/ci.sh calls a bare python3, so the test interpreter comes first on PATH.
PATH = f"{Path(sys.executable).parent}:/usr/bin:/bin"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_bun_deps", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cbd = _load()

# Mirrors the shape of the real bun.lock, including a workspace-scoped override and the
# trailing commas Bun writes.
ROOT_LOCK = """{
  "lockfileVersion": 2,
  "workspaces": {
    "": {
      "name": "qdash-workspace",
      "dependencies": { "zod": "^4.4.3", },
    },
    "packages/pi-qcaleval": {
      "name": "@oqtopus-team/pi-qcaleval",
      "dependencies": {
        "@earendil-works/pi-ai": "1.7.0",
        "@oqtopus-team/pi-qdash": "workspace:*",
      },
      "peerDependencies": { "left-pad": "*", },
    },
    "clients/typescript": {
      "name": "@oqtopus-team/qdash-client",
      "devDependencies": { "@types/node": "^24.0.0", },
    },
    "ui": {
      "name": "ui",
      "dependencies": { "react": "^19.0.0", },
    },
  },
  "packages": {
    "zod": ["zod@4.4.3", "", {}, "sha512-a"],
    "@earendil-works/pi-ai": ["@earendil-works/pi-ai@1.7.0", "", {}, "sha512-b"],
    "@oqtopus-team/pi-qdash": ["@oqtopus-team/pi-qdash@workspace:packages/pi-qdash"],
    "left-pad": ["left-pad@1.3.0", "", {}, "sha512-c"],
    "@types/node": ["@types/node@22.20.7", "", {}, "sha512-d"],
    "@oqtopus-team/qdash-client/@types/node": ["@types/node@24.19.4", "", {}, "sha512-e"],
    "react": ["react@19.2.0", "", {}, "sha512-f"],
  }
}
"""


def _install(base: Path, package: str, version: str) -> None:
    directory = base / "node_modules" / package
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "package.json").write_text(json.dumps({"name": package, "version": version}))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout whose installed packages all match the lockfile."""
    (tmp_path / "bun.lock").write_text(ROOT_LOCK)
    _install(tmp_path, "zod", "4.4.3")
    # Hoisted to the root, so the lookup from the workspace walks up to find it.
    _install(tmp_path, "@earendil-works/pi-ai", "1.7.0")
    _install(tmp_path / "clients/typescript", "@types/node", "24.19.4")
    _install(tmp_path / "ui", "react", "19.2.0")
    return tmp_path


def _run(repo: Path, *args: str, devcontainer: bool = False) -> subprocess.CompletedProcess[str]:
    env = {"PATH": PATH}
    if devcontainer:
        env["QDASH_DEV_HOST"] = "devcontainer"
    return subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(SCRIPT), "--root", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _snapshot(base: Path) -> dict[str, tuple[int, int]]:
    return {
        str(p.relative_to(base)): (p.stat().st_mtime_ns, p.stat().st_size)
        for p in sorted(base.rglob("*"))
    }


@pytest.mark.parametrize("args", [(), ("--hint-only",)])
def test_matching_install_is_silent_and_passes(repo: Path, args: tuple[str, ...]) -> None:
    result = _run(repo, *args)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_detects_drift_missing_packages_and_scoped_overrides(repo: Path) -> None:
    _install(repo, "@earendil-works/pi-ai", "1.6.1")
    # The unscoped @types/node entry (22.x) must not be what the client workspace expects.
    _install(repo / "clients/typescript", "@types/node", "22.20.7")
    shutil.rmtree(repo / "node_modules/zod")

    mismatches = cbd.find_mismatches(repo, cbd.load_lockfile(repo / "bun.lock"))

    assert {m.describe() for m in mismatches} == {
        ".: zod (installed missing, lockfile 4.4.3)",
        "packages/pi-qcaleval: @earendil-works/pi-ai (installed 1.6.1, lockfile 1.7.0)",
        "clients/typescript: @types/node (installed 22.20.7, lockfile 24.19.4)",
    }


def test_peer_dependencies_and_workspace_links_are_not_required(repo: Path) -> None:
    assert not (repo / "node_modules/left-pad").exists()
    assert not (repo / "node_modules/@oqtopus-team/pi-qdash").exists()

    assert cbd.find_mismatches(repo, cbd.load_lockfile(repo / "bun.lock")) == []


def test_root_drift_names_only_the_root_sync_command_on_the_host(repo: Path) -> None:
    _install(repo, "@earendil-works/pi-ai", "1.6.1")

    result = _run(repo)

    assert result.returncode == 1
    assert "packages/pi-qcaleval: @earendil-works/pi-ai (installed 1.6.1, lockfile 1.7.0)" in (
        result.stderr
    )
    assert "  mise exec -- bun install --frozen-lockfile\n" in result.stderr
    assert "  mise run check\n" in result.stderr


def test_ui_drift_names_the_root_sync_command(repo: Path) -> None:
    shutil.rmtree(repo / "ui/node_modules")

    result = _run(repo, "--hint-only")

    assert result.returncode == 0
    assert "ui: react (installed missing, lockfile 19.2.0)" in result.stderr
    assert "  mise exec -- bun install --frozen-lockfile\n" in result.stderr
    assert "--cwd" not in result.stderr


def test_devcontainer_guidance_drops_the_mise_prefix(repo: Path) -> None:
    _install(repo, "zod", "4.0.0")
    _install(repo / "ui", "react", "18.0.0")

    result = _run(repo, "--hint-only", devcontainer=True)

    assert result.returncode == 0
    assert "mise" not in result.stderr
    assert "ui: react (installed 18.0.0, lockfile 19.2.0)" in result.stderr
    assert result.stderr.splitlines()[-2:] == [
        "  bun install --frozen-lockfile",
        "  ./scripts/ci.sh check",
    ]


def test_long_mismatch_lists_are_truncated() -> None:
    mismatches = [cbd.Mismatch(".", f"pkg-{i}", None, "1.0.0") for i in range(8)]

    text = cbd.format_guidance([(cbd.SCOPES[0], mismatches)], in_devcontainer=False)

    assert "pkg-4" in text and "pkg-5" not in text
    assert "    ... and 3 more" in text


def test_unreadable_lockfile_is_skipped(repo: Path) -> None:
    (repo / "bun.lock").write_text("{ not json")

    assert _run(repo).returncode == 0


def test_checking_writes_nothing(repo: Path) -> None:
    _install(repo, "@earendil-works/pi-ai", "1.6.1")
    shutil.rmtree(repo / "ui/node_modules")
    before = _snapshot(repo)

    _run(repo)
    _run(repo, "--hint-only")

    assert _snapshot(repo) == before


def test_jsonc_keeps_string_contents_and_drops_comments_and_trailing_commas() -> None:
    text = """{
      // line comment, with a comma,
      "a": "x,}y,]z // not a comment /* nor this */",
      /* block, comment */ "b": ["q\\"uote,]", 1, /* inner */ ],
      "c": { "d": 2, // trailing comment
      },
    }"""

    assert json.loads(cbd.strip_jsonc(text)) == {
        "a": "x,}y,]z // not a comment /* nor this */",
        "b": ['q"uote,]', 1],
        "c": {"d": 2},
    }


@pytest.mark.parametrize("text", ["[1/* c */2]", '{"a": 1 /* never closed', '{"a": 1, /* open'])
def test_jsonc_rejects_comments_that_would_corrupt_tokens(text: str) -> None:
    with pytest.raises(ValueError):
        json.loads(cbd.strip_jsonc(text))


def test_unterminated_block_comment_makes_the_lockfile_unreadable(repo: Path) -> None:
    (repo / "bun.lock").write_text(ROOT_LOCK + "/* truncated")

    assert cbd.load_lockfile(repo / "bun.lock") is None


def test_package_in_both_sections_is_reported_once(repo: Path) -> None:
    lock = cbd.load_lockfile(repo / "bun.lock")
    lock["workspaces"][""]["devDependencies"] = {"zod": "^4.4.3"}
    _install(repo, "zod", "4.0.0")

    assert [m.describe() for m in cbd.find_mismatches(repo, lock)] == [
        ".: zod (installed 4.0.0, lockfile 4.4.3)"
    ]


@pytest.mark.parametrize("manifest", ["{ not json", '{"name": "zod"}', '{"version": 4}', "[]"])
def test_unreadable_manifest_is_not_reported_as_missing(repo: Path, manifest: str) -> None:
    (repo / "node_modules/zod/package.json").write_text(manifest)

    mismatches = cbd.find_mismatches(repo, cbd.load_lockfile(repo / "bun.lock"))

    assert [m.describe() for m in mismatches] == [".: zod (installed unreadable, lockfile 4.4.3)"]


def _failing_check(repo: Path) -> subprocess.CompletedProcess[str]:
    """Run the real check of scripts/ci.sh, whose first command, uv, fails."""
    (repo / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/ci.sh", repo / "scripts")
    shutil.copy(SCRIPT, repo / "scripts")
    (repo / "scripts/check_betterleaks_version.sh").touch()
    uv = repo / "bin/uv"
    uv.parent.mkdir()
    uv.write_text('#!/bin/sh\necho "lint failed: E501" >&2\nexit 7\n')
    uv.chmod(0o755)
    return subprocess.run(  # noqa: S603 - the repository's own script
        [repo / "scripts/ci.sh", "check"],
        capture_output=True,
        text=True,
        env={"PATH": f"{uv.parent}:{PATH}", "HOME": str(repo)},
        check=False,
    )


def test_failing_check_with_stale_deps_keeps_its_error_and_ends_with_the_hint(
    repo: Path,
) -> None:
    _install(repo, "@earendil-works/pi-ai", "1.6.1")

    result = _failing_check(repo)

    assert result.returncode == 7
    lines = result.stderr.splitlines()
    error = lines.index("lint failed: E501")
    hint = lines.index("Installed Bun dependencies differ from the committed lockfile:")
    assert error < hint
    assert "  mise exec -- bun install --frozen-lockfile" in lines[hint:]
    assert lines[-1] == (
        "Inside the DevContainer, drop the 'mise exec --' prefix and run './scripts/ci.sh check'."
    )


def test_failing_check_with_matching_deps_adds_no_hint(repo: Path) -> None:
    result = _failing_check(repo)

    assert result.returncode == 7
    assert "lint failed: E501" in result.stderr
    assert "Bun dependencies" not in result.stderr + result.stdout
