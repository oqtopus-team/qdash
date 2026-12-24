"""Git operations on the configuration repository, shared by the API and the workflow.

Every reader and writer of the configuration repository (``CONFIG_REPO_URL``) resolves
the branch from ``github.branch`` in ``config/app/workflow.yaml`` and uses these helpers
to clone, update, commit as the bot, push, and sync a local checkout.

Git errors can carry the credentialed URL or the token. The helpers let
``GitCommandError`` propagate so each caller keeps its own error contract; callers pass
any Git output they report through :func:`redact_credentials` and drop the raw cause.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit, urlunsplit

from git import Repo

from qdash.common.config.loader import ConfigLoader
from qdash.common.utils.commit_message import format_machine_commit_message
from qdash.common.utils.datetime import now_iso

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NO_CHANGES = "No changes to commit"
NO_FILES = "No files to commit"
DEFAULT_BRANCH = "main"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "github-actions[bot]@users.noreply.github.com"

_CREDENTIAL_ENV = ("GITHUB_USER", "GITHUB_TOKEN", "CONFIG_REPO_URL")
# The user and password part of a URL, e.g. ``https://user:token@github.com``.
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^@/\s]+@")
# Git reads this helper's answer from the environment, so the token never enters a URL.
_CREDENTIAL_HELPER = (
    '!f() { echo "username=$QDASH_GIT_USER"; echo "password=$QDASH_GIT_TOKEN"; }; f'
)


@dataclass(frozen=True)
class ConfigCommit:
    """A configuration repository commit.

    Attributes:
        sha: Full commit SHA.
        message: Commit message, stripped.
        changed: Whether the operation created this commit; ``False`` when the
            content already matched the branch and ``sha`` is its unchanged head.
    """

    sha: str
    message: str
    changed: bool = True


def config_github_credentials_available() -> bool:
    """Whether the configuration repository URL and GitHub credentials are all set."""
    return all(os.getenv(key) for key in _CREDENTIAL_ENV)


def config_github_settings() -> dict[str, Any]:
    """The ``github`` mapping of ``config/app/workflow.yaml``, empty when unset."""
    settings = ConfigLoader.load_workflow().get("github") or {}
    if not isinstance(settings, dict):
        raise ValueError("workflow.github must be a mapping")  # noqa: TRY004 - invalid config value
    return settings


def configured_branch(settings: Mapping[str, Any] | None = None) -> str:
    """The configuration repository branch, ``github.branch``, defaulting to ``main``."""
    if settings is None:
        settings = config_github_settings()
    branch = settings.get("branch", DEFAULT_BRANCH)
    if not isinstance(branch, str) or not branch:
        raise ValueError("workflow.github.branch must be a non-empty string")
    return branch


def redact_credentials(text: str, *secrets: str) -> str:
    """Return ``text`` without URL credentials, the GitHub token, or other ``secrets``."""
    redacted = _URL_CREDENTIALS.sub(r"\g<scheme>***@", text)
    token = os.getenv("GITHUB_TOKEN", "")
    for secret in (*secrets, token, quote(token, safe="")):
        if secret:
            redacted = redacted.replace(secret, "***")
    return redacted


def config_repo_display_url() -> str:
    """``CONFIG_REPO_URL`` with any credentials removed, for messages and logs."""
    return redact_credentials(os.getenv("CONFIG_REPO_URL", ""))


def validated_repo_url(repo_url: str, *, name: str = "CONFIG_REPO_URL") -> str:
    """Return a repository URL that is safe to send credentials to, without userinfo.

    A ``file://`` URL (a local mirror) is returned unchanged. Any other URL must be
    HTTPS so the credential helper never sends the token in clear text; credentials
    embedded in the URL are dropped so they never reach git's argv or ``.git/config``.
    """
    parsed = urlsplit(repo_url)
    if parsed.scheme == "file":
        return repo_url
    if parsed.scheme != "https" or parsed.hostname is None or parsed.hostname == "":
        raise ValueError(f"{name} must be an HTTPS repository URL")
    host = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def config_repo_url() -> str:
    """The validated, credential-free ``CONFIG_REPO_URL``; credentials must also be set."""
    if not config_github_credentials_available():
        raise RuntimeError(
            "Missing required environment variables: GITHUB_USER, GITHUB_TOKEN, CONFIG_REPO_URL"
        )
    return validated_repo_url(os.environ["CONFIG_REPO_URL"])


def git_credential_env(safe_directory: Path | None = None) -> dict[str, str]:
    """Environment that authenticates git commands without putting the token in a URL.

    ``safe_directory`` marks a checkout owned by another user (a bind mount read by
    a root process) as safe for this process only, instead of a global git config.
    GitHub credentials go through a one-shot credential helper, so the token never
    lands in a remote URL that ``.git/config`` would keep in plain text.
    """
    entries: list[tuple[str, str]] = []
    if safe_directory is not None:
        entries.append(("safe.directory", str(safe_directory)))
    github_user = os.getenv("GITHUB_USER", "")
    github_token = os.getenv("GITHUB_TOKEN", "")
    env = {"GIT_TERMINAL_PROMPT": "0"}
    if github_user and github_token:
        env["QDASH_GIT_USER"] = github_user
        env["QDASH_GIT_TOKEN"] = github_token
        entries.append(("credential.helper", _CREDENTIAL_HELPER))
    env["GIT_CONFIG_COUNT"] = str(len(entries))
    for index, (key, value) in enumerate(entries):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def repo_relative_path(name: str) -> str:
    """Validate a path inside the repository and return it in POSIX form."""
    path = Path(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid configuration repository path")
    return path.as_posix()


def commit_text(message: str | bytes) -> str:
    """A GitPython commit message as stripped text."""
    text = message if isinstance(message, str) else message.decode("utf-8")
    return text.strip()


def clone_config_repo(
    directory: Path,
    branch: str,
    *,
    repo_url: str | None = None,
    timeout: float | None = None,
) -> Repo:
    """Shallow-clone ``branch`` of the configuration repository into ``directory``.

    Credentials go through :func:`git_credential_env` for the clone and every later
    command on the returned repository, so the token is never written to the clone's
    ``.git/config`` or passed on a command line.
    """
    env = git_credential_env()
    repo = Repo.clone_from(
        repo_url or config_repo_url(),
        str(directory),
        branch=branch,
        depth=1,
        kill_after_timeout=timeout,
        env=env,
    )
    repo.git.update_environment(**env)
    return repo


def fetch_branch(repo: Repo, branch: str) -> None:
    """Fetch ``branch`` into ``origin/<branch>``, even in a single-branch shallow clone."""
    repo.remotes.origin.fetch(f"+refs/heads/{branch}:refs/remotes/origin/{branch}")


def reset_to_remote(repo: Repo, branch: str) -> None:
    """Fetch ``branch`` and hard-reset the working tree to ``origin/<branch>``."""
    fetch_branch(repo, branch)
    repo.git.reset("--hard", f"origin/{branch}")


def commit_staged_as_bot(repo: Repo, message: str, *, timestamp: str | None = None) -> str | None:
    """Commit the index as the bot and return the commit message.

    Returns ``None`` without committing when the index matches ``HEAD``.
    """
    if not repo.index.diff("HEAD"):
        return None
    repo.git.config("user.name", BOT_NAME)
    repo.git.config("user.email", BOT_EMAIL)
    commit_message = format_machine_commit_message(message, timestamp or now_iso())
    repo.index.commit(commit_message)
    return commit_message


def push_to_remote(repo: Repo, refspec: str, *, timeout: float | None = None) -> None:
    """Push ``refspec`` to ``origin`` and raise when the remote rejects it."""
    results = repo.remotes.origin.push(refspec=refspec, kill_after_timeout=timeout)
    if not results:
        raise RuntimeError("No push result returned")
    results.raise_if_error()


def publish_config_files(
    write: Callable[[Path], Sequence[str]],
    message: str,
    branch: str,
    *,
    repo_url: str | None = None,
    timeout: float | None = None,
) -> ConfigCommit:
    """Publish files to ``branch`` in one bot commit through a temporary clone.

    ``write`` receives the clone's directory, writes the files, and returns their
    repository-relative paths. The live working tree is never modified.
    """
    with (
        TemporaryDirectory(prefix="qdash-config-push-") as directory,
        clone_config_repo(Path(directory), branch, repo_url=repo_url, timeout=timeout) as repo,
    ):
        repo.index.add([repo_relative_path(name) for name in write(Path(directory))])
        commit_message = commit_staged_as_bot(repo, message)
        if commit_message is None:
            head = repo.head.commit
            return ConfigCommit(head.hexsha, commit_text(head.message), changed=False)
        push_to_remote(repo, f"HEAD:refs/heads/{branch}", timeout=timeout)
        return ConfigCommit(repo.head.commit.hexsha, commit_message.strip())


def pull_config_tree(target_dir: Path, branch: str) -> ConfigCommit:
    """Copy the files of ``branch`` into ``target_dir`` and return the pulled commit.

    Files in ``target_dir`` that the branch does not have are left in place, and a
    ``.git`` directory in ``target_dir`` is not touched.
    """
    with (
        TemporaryDirectory(prefix="qdash-config-pull-") as directory,
        clone_config_repo(Path(directory), branch) as repo,
    ):
        target_dir.mkdir(parents=True, exist_ok=True)
        for item in Path(directory).iterdir():
            if item.name == ".git":
                continue
            destination = target_dir / item.name
            if item.is_dir():
                shutil.copytree(item, destination, dirs_exist_ok=True)
            else:
                shutil.copy2(item, destination)
        head = repo.head.commit
        return ConfigCommit(head.hexsha, commit_text(head.message), changed=False)


def sync_local_checkout(path: Path, branch: str) -> bool:
    """Reset a local checkout to ``origin/<branch>``; ``False`` when it is not a checkout.

    Used after a push through a temporary clone, so the local ``.git`` state matches
    what was just pushed and ``git status`` is clean.
    """
    if not (path / ".git").exists():
        return False
    with Repo(path) as repo:
        validated_repo_url(repo.remotes.origin.url, name="origin")
        repo.git.update_environment(**git_credential_env(path))
        reset_to_remote(repo, branch)
    return True


def push_config_files(files: Mapping[str, bytes], message: str, branch: str | None = None) -> str:
    """Publish an immutable file snapshot in one commit and return the branch head SHA.

    ``branch`` defaults to ``github.branch``. When the content already matches the
    branch, nothing is committed and the unchanged head SHA is returned.
    """
    if not files:
        raise ValueError("No configuration files to push")
    snapshot = {repo_relative_path(name): content for name, content in files.items()}
    if not config_github_credentials_available():
        raise RuntimeError("Configuration repository credentials are incomplete")
    repo_url = config_repo_url()
    target_branch = branch or configured_branch()

    def write(directory: Path) -> list[str]:
        for name, content in snapshot.items():
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return list(snapshot)

    try:
        return publish_config_files(
            write, message, target_branch, repo_url=repo_url, timeout=30
        ).sha
    except Exception:
        # Git errors can contain the authenticated URL; never expose credentials.
        raise RuntimeError(
            "GitHub synchronization failed; check repository access and retry"
        ) from None
