"""A local bare configuration repository for Git sync tests; no network is used.

The remote has a ``main`` branch and a ``calibration`` branch with different content,
so a test can tell which branch an operation read or wrote.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from git import Repo

from qdash.common.config.loader import ConfigLoader

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

PARAMS = "chip/params/params.yaml"
TOKEN = "planted-token-0123456789"  # noqa: S105 - test value


def make_remote(tmp_path: Path) -> Path:
    """Create a bare repository whose branches hold ``branch: <name>`` in ``PARAMS``."""
    seed_dir = tmp_path / "seed"
    seed = Repo.init(seed_dir, initial_branch="main")
    (seed_dir / "chip" / "params").mkdir(parents=True)
    (seed_dir / PARAMS).write_text("branch: main\n", encoding="utf-8")
    seed.index.add([PARAMS])
    seed.index.commit("Seed main")
    seed.git.checkout("-b", "calibration")
    (seed_dir / PARAMS).write_text("branch: calibration\n", encoding="utf-8")
    seed.index.add([PARAMS])
    seed.index.commit("Seed calibration")
    seed.git.checkout("main")
    remote = tmp_path / "remote.git"
    Repo.clone_from(str(seed_dir), str(remote), bare=True).close()
    seed.close()
    return remote


def use_remote(monkeypatch: pytest.MonkeyPatch, remote: Path, branch: str) -> None:
    """Point the configuration repository at ``remote`` and ``github.branch`` at ``branch``."""
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("CONFIG_REPO_URL", remote.as_uri())
    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: {"github": {"branch": branch}})


def remote_file(remote: Path, branch: str, path: str = PARAMS) -> str:
    """The content of ``path`` on ``branch`` of the remote."""
    with Repo(remote) as repo:
        return str(repo.git.show(f"{branch}:{path}")) + "\n"


def remote_head(remote: Path, branch: str) -> str:
    """The full SHA of ``branch`` on the remote."""
    with Repo(remote) as repo:
        return str(repo.commit(branch).hexsha)


def advance_remote(remote: Path, branch: str, work_dir: Path, content: str) -> str:
    """Commit ``content`` to ``PARAMS`` on the remote ``branch`` and return the new SHA."""
    with Repo.clone_from(remote.as_uri(), str(work_dir), branch=branch) as repo:
        (work_dir / PARAMS).write_text(content, encoding="utf-8")
        repo.index.add([PARAMS])
        repo.index.commit(f"Advance {branch}")
        repo.remotes.origin.push(f"HEAD:refs/heads/{branch}").raise_if_error()
        return str(repo.head.commit.hexsha)
