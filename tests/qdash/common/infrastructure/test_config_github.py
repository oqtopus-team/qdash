"""Shared configuration repository Git operations, against mocks and local bare repositories."""

from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from git import Repo
from git.exc import GitCommandError
from tests.qdash._config_remote import (
    PARAMS,
    TOKEN,
    advance_remote,
    make_remote,
    remote_file,
    remote_head,
    use_remote,
)

from qdash.common.config.loader import ConfigLoader
from qdash.common.infrastructure.config_github import (
    clone_config_repo,
    config_github_credentials_available,
    config_repo_url,
    configured_branch,
    fetch_branch,
    git_credential_env,
    push_config_files,
    redact_credentials,
    sync_local_checkout,
)


@pytest.fixture
def repository(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_USER", "tester")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")
    repo = MagicMock()
    repo.__enter__.return_value = repo
    repo.head.commit.hexsha = "abc123"
    repo.index.diff.return_value = [object()]
    repo.remotes.origin.push.return_value = MagicMock()
    monkeypatch.setattr(
        "qdash.common.infrastructure.config_github.Repo.clone_from", lambda *args, **kwargs: repo
    )
    return repo


def test_publishes_files_in_one_commit(repository):
    assert push_config_files({"chip/params/readout.yaml": b"data: {}\n"}, "manual edit") == "abc123"
    repository.index.add.assert_called_once_with(["chip/params/readout.yaml"])
    repository.index.commit.assert_called_once()
    repository.remotes.origin.push.return_value.raise_if_error.assert_called_once()


def test_rejected_push_is_not_success_and_does_not_leak_credentials(repository):
    repository.remotes.origin.push.return_value.raise_if_error.side_effect = RuntimeError(
        "test-token"
    )
    with pytest.raises(RuntimeError, match="synchronization failed") as error:
        push_config_files({"chip/params/readout.yaml": b"data: {}\n"}, "manual edit")
    assert "test-token" not in str(error.value)


def test_unchanged_content_needs_no_new_commit(repository):
    repository.index.diff.return_value = []
    assert push_config_files({"chip/params/readout.yaml": b"data: {}\n"}, "manual edit") == "abc123"
    repository.index.commit.assert_not_called()
    repository.remotes.origin.push.assert_not_called()


def test_rejected_git_command_does_not_leak_credentials(monkeypatch, tmp_path):
    use_remote(monkeypatch, tmp_path, "main")
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")

    def clone_from(url, *_args, **_kwargs):
        raise GitCommandError(["git", "clone", url], 128, f"fatal: denied for {url}")

    monkeypatch.setattr(Repo, "clone_from", clone_from)
    with pytest.raises(RuntimeError, match="synchronization failed") as error:
        push_config_files({PARAMS: b"x: 1\n"}, "manual edit")
    assert TOKEN not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize(
    ("settings", "expected"),
    [({}, "main"), ({"github": None}, "main"), ({"github": {"branch": "develop"}}, "develop")],
)
def test_configured_branch_reads_workflow_yaml(monkeypatch, settings, expected):
    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: settings)
    assert configured_branch() == expected


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"github": "main"}, r"workflow\.github must be a mapping"),
        ({"github": {"branch": ""}}, r"workflow\.github\.branch must be a non-empty string"),
        ({"github": {"branch": 3}}, r"workflow\.github\.branch must be a non-empty string"),
    ],
)
def test_configured_branch_rejects_invalid_settings(monkeypatch, settings, message):
    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: settings)
    with pytest.raises(ValueError, match=message):
        configured_branch()


def test_config_repo_url_drops_embedded_credentials(monkeypatch):
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("CONFIG_REPO_URL", "https://old:secret@github.com/org/config.git")
    assert config_repo_url() == "https://github.com/org/config.git"


@pytest.mark.parametrize(
    "url", ["http://github.com/org/config.git", "git@github.com:org/config.git", "https:///x"]
)
def test_config_repo_url_requires_https(monkeypatch, url):
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("CONFIG_REPO_URL", url)
    with pytest.raises(ValueError, match="HTTPS"):
        config_repo_url()


def test_config_repo_url_requires_all_variables(monkeypatch):
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/org/config.git")
    assert not config_github_credentials_available()
    with pytest.raises(RuntimeError, match="Missing required environment variables"):
        config_repo_url()


def test_clone_keeps_the_token_out_of_git_config(monkeypatch, tmp_path):
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    url = "https://github.com/example/config.git"
    monkeypatch.setenv("CONFIG_REPO_URL", url)
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(f'[url "{remote.as_uri()}"]\n\tinsteadOf = {url}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    clone_dir = tmp_path / "clone"

    with clone_config_repo(clone_dir, "calibration") as repo:
        assert repo.remotes.origin.url == url
        assert "credential.helper" in repo.git.environment().values()
        fetch_branch(repo, "main")

    assert (clone_dir / PARAMS).read_text() == "branch: calibration\n"
    stored = (clone_dir / ".git" / "config").read_text()
    assert TOKEN not in stored
    assert quote(TOKEN, safe="") not in stored
    assert "bot" not in stored


def test_publish_passes_no_credentials_on_the_command_line(monkeypatch, tmp_path):
    use_remote(monkeypatch, make_remote(tmp_path), "calibration")
    monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")
    seen = {}

    def clone_from(url, *_args, **kwargs):
        seen.update(url=url, env=kwargs.get("env"))
        raise GitCommandError(["git", "clone", url], 128, "denied")

    monkeypatch.setattr(Repo, "clone_from", clone_from)
    with pytest.raises(RuntimeError, match="synchronization failed"):
        push_config_files({PARAMS: b"x: 1\n"}, "manual edit")
    assert seen["url"] == "https://github.com/example/config.git"
    assert seen["env"]["QDASH_GIT_TOKEN"] == TOKEN


def test_redact_credentials_removes_url_userinfo_and_the_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "to/ken")
    text = "https://bot:to%2Fken@github.com/x.git failed; token to/ken, quoted to%2Fken, extra s3"
    assert redact_credentials(text, "s3") == (
        "https://***@github.com/x.git failed; token ***, quoted ***, extra ***"
    )


def test_push_config_files_publishes_to_the_configured_branch(monkeypatch, tmp_path):
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    main_before = remote_head(remote, "main")

    sha = push_config_files({PARAMS: b"branch: published\n"}, "manual edit")

    assert sha == remote_head(remote, "calibration")
    assert remote_file(remote, "calibration") == "branch: published\n"
    assert remote_head(remote, "main") == main_before
    assert push_config_files({PARAMS: b"branch: published\n"}, "manual edit") == sha
    assert push_config_files({PARAMS: b"branch: main\n"}, "same", branch="main") == main_before


def test_push_config_files_reports_a_rejected_push(monkeypatch, tmp_path):
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    with pytest.raises(RuntimeError, match="synchronization failed"):
        push_config_files({PARAMS: b"branch: published\n"}, "manual edit")
    assert remote_file(remote, "calibration") == "branch: calibration\n"


def test_sync_local_checkout_follows_the_given_branch(monkeypatch, tmp_path):
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    local = tmp_path / "local"
    Repo.clone_from(remote.as_uri(), str(local), branch="main", depth=1).close()
    pushed = advance_remote(remote, "calibration", tmp_path / "other", "branch: pushed\n")

    assert sync_local_checkout(local, "calibration") is True
    assert (local / PARAMS).read_text() == "branch: pushed\n"
    with Repo(local) as repo:
        assert repo.head.commit.hexsha == pushed
    assert sync_local_checkout(tmp_path / "missing", "calibration") is False


def test_git_credential_env_without_a_safe_directory(monkeypatch):
    monkeypatch.setenv("GITHUB_USER", "bot")
    monkeypatch.setenv("GITHUB_TOKEN", "s3cret")
    env = git_credential_env()
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "credential.helper"
    assert "s3cret" not in env["GIT_CONFIG_VALUE_0"]
