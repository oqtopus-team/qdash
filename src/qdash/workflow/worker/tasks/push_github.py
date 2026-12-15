from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from git.exc import GitCommandError, InvalidGitRepositoryError
from prefect import get_run_logger, task

from qdash.common.infrastructure.config_github import (
    NO_CHANGES,
    NO_FILES,
    configured_branch,
    publish_config_files,
    redact_credentials,
    repo_relative_path,
    sync_local_checkout,
)

if TYPE_CHECKING:
    import logging


def _default_local_repo_path() -> Path | None:
    """The default backend's configuration repository checkout, or ``None`` if it syncs none."""
    from qdash.workflow.backends.adapters import backend_synced_config_layout
    from qdash.workflow.backends.registry import backend_class

    layout = backend_synced_config_layout(backend_class())
    return layout.config_base if layout is not None else None


def _sync_local_repo(
    branch: str,
    logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
    local_repo_path: Path | None = None,
) -> None:
    """Sync the local configuration git repository to match the remote after push.

    ``local_repo_path`` defaults to the default backend's configuration
    repository checkout; nothing happens when the backend syncs none.

    This resets the local .git state so that ``git status`` shows clean
    after parameters have been pushed to the remote.

    Note: This intentionally uses ``git reset --hard`` because the local
    working tree changes have already been pushed to the remote via a
    temporary clone.  The reset simply brings the local .git state in line
    with what was just pushed.
    """
    if local_repo_path is None:
        local_repo_path = _default_local_repo_path()
    if local_repo_path is None:
        return

    try:
        if sync_local_checkout(local_repo_path, branch):
            logger.info("Synced local config repo to origin/%s", branch)
    except (GitCommandError, InvalidGitRepositoryError) as e:
        logger.warning("Failed to sync local config repo: %s", redact_credentials(str(e)))
    except Exception:
        logger.exception("Unexpected error during local repo sync")


def _push_files(
    files: list[tuple[Path, str]],
    commit_message: str,
    branch: str | None,
    sync_local: bool,
    logger: logging.Logger | logging.LoggerAdapter[logging.Logger],
) -> str:
    """Push ``(source, repo_subpath)`` files in one commit and return the short SHA.

    Returns ``NO_CHANGES`` without committing when the files match the branch.
    The local configuration repository is synced only after a successful push.
    """
    target_branch = branch or configured_branch()

    def write(directory: Path) -> list[str]:
        names = [repo_relative_path(subpath) for _, subpath in files]
        for (source, _), name in zip(files, names, strict=True):
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        return names

    commit = publish_config_files(write, commit_message, target_branch)
    if not commit.changed:
        logger.info(NO_CHANGES)
        return NO_CHANGES
    if sync_local:
        _sync_local_repo(target_branch, logger)
    return commit.sha[:8]


def _git_push_failed(error: GitCommandError) -> RuntimeError:
    return RuntimeError(f"Git push failed: {redact_credentials(str(error.stderr))}")


@task(task_run_name="Push GitHub")
def push_github(
    source_path: str,
    repo_subpath: str,
    commit_message: str = "Update calib_note.json",
    branch: str | None = None,
    sync_local: bool = True,
) -> str:
    """Push one local file to the GitHub configuration repository.

    Args:
    ----
        source_path: Local path to the updated file
        repo_subpath: Relative path inside the repo to replace
        commit_message: Commit message
        branch: Branch to push to; defaults to ``github.branch`` in ``workflow.yaml``
        sync_local: Whether to sync the local config repo after a successful push

    Returns:
    -------
        str: Short commit SHA, or ``"No changes to commit"``

    """
    try:
        logger = get_run_logger()
        return _push_files(
            [(Path(source_path), repo_subpath)], commit_message, branch, sync_local, logger
        )
    except GitCommandError as e:
        # Drop the raw GitCommandError: its message can carry the credentialed URL.
        raise _git_push_failed(e) from None
    except Exception as e:
        raise RuntimeError(f"Push failed: {redact_credentials(str(e))}") from e


@task(task_run_name="Push GitHub Batch")
def push_github_batch(
    files: list[tuple[str, str]],
    commit_message: str = "Update files",
    branch: str | None = None,
    sync_local: bool = True,
) -> str:
    """Push multiple files to GitHub repository in a single commit.

    Args:
    ----
        files: List of (source_path, repo_subpath) tuples
        commit_message: Commit message
        branch: Branch to push to; defaults to ``github.branch`` in ``workflow.yaml``
        sync_local: Whether to sync the local config repo after a successful push

    Returns:
    -------
        str: Short commit SHA, ``"No changes to commit"``, or ``"No files to commit"``

    """
    try:
        logger = get_run_logger()
        existing: list[tuple[Path, str]] = []
        for source_path, repo_subpath in files:
            if not Path(source_path).exists():
                logger.warning("Source file not found, skipping: %s", source_path)
                continue
            existing.append((Path(source_path), repo_subpath))

        if not existing:
            logger.info(NO_FILES)
            return NO_FILES

        commit_sha = _push_files(existing, commit_message, branch, sync_local, logger)
    except GitCommandError as e:
        # Drop the raw GitCommandError: its message can carry the credentialed URL.
        raise _git_push_failed(e) from None
    except Exception as e:
        raise RuntimeError(f"Push failed: {redact_credentials(str(e))}") from e

    if commit_sha != NO_CHANGES:
        logger.info("Pushed %s files in single commit", len(existing))
    return commit_sha
