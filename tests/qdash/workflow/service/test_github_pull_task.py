"""pull_github copies the configured branch of a local bare repository into a directory."""

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from git import Repo
from git.exc import GitCommandError

from qdash.workflow.service._internal.github_tasks import pull_github
from tests.qdash._config_remote import (
    PARAMS,
    TOKEN,
    make_remote,
    remote_head,
    use_remote,
)


@pytest.fixture(autouse=True)
def run_logger(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    logger = MagicMock(spec=logging.Logger)
    monkeypatch.setattr(
        "qdash.workflow.service._internal.github_tasks.get_run_logger", lambda: logger
    )
    return logger


@pytest.mark.parametrize("branch", ["main", "calibration"])
def test_pulls_the_branch_configured_in_workflow_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, branch)
    target = tmp_path / "config"
    target.mkdir()
    (target / "local-only.yaml").write_text("kept\n", encoding="utf-8")

    sha = pull_github(target_dir=target)

    assert sha == remote_head(remote, branch)[:8]
    assert (target / PARAMS).read_text() == f"branch: {branch}\n"
    assert (target / "local-only.yaml").read_text() == "kept\n"
    assert not (target / ".git").exists()


def test_explicit_branch_overrides_the_configured_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")

    sha = pull_github(target_dir=tmp_path / "config", branch="main")

    assert sha == remote_head(remote, "main")[:8]
    assert (tmp_path / "config" / PARAMS).read_text() == "branch: main\n"


def test_missing_branch_fails_without_touching_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_remote(monkeypatch, make_remote(tmp_path), "develop")

    with pytest.raises(RuntimeError, match="Git operation failed"):
        pull_github(target_dir=tmp_path / "config")

    assert not (tmp_path / "config").exists()


def test_invalid_configured_branch_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_remote(monkeypatch, make_remote(tmp_path), "")

    with pytest.raises(RuntimeError, match=r"workflow\.github\.branch must be a non-empty string"):
        pull_github(target_dir=tmp_path / "config")


def test_missing_credentials_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_remote(monkeypatch, make_remote(tmp_path), "main")
    monkeypatch.delenv("GITHUB_TOKEN")

    with pytest.raises(RuntimeError, match="Missing required environment variables"):
        pull_github(target_dir=tmp_path / "config")


def test_git_failure_does_not_leak_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_remote(monkeypatch, tmp_path, "calibration")
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")
    stderr = f"fatal: unable to access 'https://bot:{TOKEN}@github.com/example/config.git/'"
    seen: dict[str, object] = {}

    def clone_from(url: str, *_args: object, **kwargs: object) -> Repo:
        env = kwargs.get("env")
        assert isinstance(env, dict)
        seen.update(url=url, branch=kwargs.get("branch"), token=env.get("QDASH_GIT_TOKEN"))
        raise GitCommandError(["git", "clone", url], 128, stderr)

    monkeypatch.setattr(Repo, "clone_from", clone_from)

    with pytest.raises(RuntimeError) as error:
        pull_github(target_dir=tmp_path / "config")

    assert seen == {
        "url": "https://github.com/example/config.git",
        "branch": "calibration",
        "token": TOKEN,
    }
    assert TOKEN not in str(error.value)
    assert str(error.value).startswith(
        "Git operation failed for https://github.com/example/config.git: "
    )
    assert "https://***@github.com/example/config.git/" in str(error.value)
    assert error.value.__cause__ is None
