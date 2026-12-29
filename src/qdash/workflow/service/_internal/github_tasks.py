"""Prefect tasks that pull and push the GitHub configuration repository.

``GitHubIntegration`` (``qdash.workflow.service.github``) drives these tasks; they
only copy files between a temporary clone and the backend's configuration checkout.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from git.exc import GitCommandError, InvalidGitRepositoryError
from prefect import get_run_logger, task

from qdash.common.infrastructure.config_github import (
    NO_CHANGES,
    NO_FILES,
    config_github_credentials_available,
    config_repo_display_url,
    configured_branch,
    publish_config_files,
    pull_config_tree,
    redact_credentials,
    repo_relative_path,
    sync_local_checkout,
)
from qdash.workflow.backends.adapters import backend_config_sync
from qdash.workflow.backends.registry import backend_class

if TYPE_CHECKING:
    import logging

    from qdash.plugin_sdk import ConfigSyncCapability


def synced_config_capability(backend_name: str | None = None) -> ConfigSyncCapability | None:
    """How ``backend_name`` syncs its configuration files with GitHub.

    ``backend_name`` defaults to the deployment's default backend. Returns ``None``
    when the backend syncs no configuration.
    """
    return backend_config_sync(backend_class(backend_name))


def synced_config_root(backend_name: str | None = None) -> Path | None:
    """The configuration repository checkout ``backend_name`` syncs, or ``None`` without one."""
    config_sync = synced_config_capability(backend_name)
    return None if config_sync is None else config_sync.synced_config_root()


@task(task_run_name="Pull GitHub")
def pull_github(target_dir: str | Path | None = None, branch: str | None = None) -> str:
    """Update configuration files from the remote repository.

    Args:
    ----
        target_dir: The directory where configuration files will be updated.
                   Defaults to the default backend's configuration repository checkout.
        branch: Branch to pull. Defaults to ``github.branch`` in ``workflow.yaml``.

    Returns:
    -------
        str: Short SHA of the pulled commit.

    Raises:
    ------
        RuntimeError: If required environment variables are missing, the default
                     backend syncs no configuration, or there are issues with
                     cloning/updating the repository.

    """
    if target_dir is None:
        config_root = synced_config_root()
        if config_root is None:
            raise RuntimeError("The default backend does not sync configuration with GitHub")
        target = config_root
    else:
        target = Path(target_dir)
    logger = get_run_logger()
    if not config_github_credentials_available():
        raise RuntimeError(
            "Missing required environment variables: GITHUB_USER, GITHUB_TOKEN, CONFIG_REPO_URL"
        )

    try:
        source_branch = branch or configured_branch()
        logger.info("Cloning branch %s to a temporary directory", source_branch)
        commit = pull_config_tree(target, source_branch)
    except GitCommandError as e:
        # Drop the raw GitCommandError: its message can carry the credentialed URL.
        raise RuntimeError(
            f"Git operation failed for {config_repo_display_url()}: "
            f"{redact_credentials(str(e.stderr))}"
        ) from None
    except Exception as e:
        raise RuntimeError(f"Failed to update config: {redact_credentials(str(e))}") from e

    logger.info("Updated to commit: %s - %s", commit.sha[:8], commit.message)
    logger.info("Config files updated successfully in: %s", target)
    return commit.sha[:8]


def sync_local_repo(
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
        local_repo_path = synced_config_root()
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
        sync_local_repo(target_branch, logger)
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
