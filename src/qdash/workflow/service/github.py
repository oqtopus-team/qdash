"""GitHub integration for FlowSession - Pull/Push functionality.

This module provides GitHub integration for calibration workflows, allowing:
- Pull: Fetch latest configuration from GitHub repository
- Push: Upload calibration results (calib_note.json and parameter YAML files)
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
from qdash.plugin_sdk.runtime import repository_subpath
from qdash.workflow.backends.adapters import synced_config_capability, synced_config_root
from qdash.workflow.execution.settings import ConfigFileType, GitHubPushConfig
from qdash.workflow.service.types import GitHubPushResultsDict

if TYPE_CHECKING:
    import logging

    from qdash.plugin_sdk import ConfigSyncCapability


class GitHubIntegration:
    """GitHub integration handler for calibration workflows.

    This class manages GitHub operations for FlowSession, including:
    - Pulling latest configuration from repository
    - Pushing calibration results

    The implementation reuses existing infrastructure:
    - pull_github task for config synchronization
    - push_github task for file uploads

    The backend's ``ConfigSyncCapability`` names the repository checkout and selects the
    files to push; this class only moves them. A backend without one, without a checkout, or
    whose ``supports_sync`` is false, does not sync: :meth:`pull_config` returns ``None`` and
    :meth:`push_files` pushes nothing.

    Attributes:
        username: Username for the calibration session
        chip_id: Target chip ID
        execution_id: Unique execution identifier
        backend_name: Backend whose configuration files are synced

    Example:
        ```python
        integration = GitHubIntegration("user", "64Qv3", "20250101-001")

        # Pull latest config
        commit_id = integration.pull_config()

        # Push results
        config = GitHubPushConfig(
            enabled=True,
            file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS]
        )
        results = integration.push_files(config)
        ```
    """

    def __init__(
        self,
        username: str,
        chip_id: str,
        execution_id: str,
        project_id: str | None = None,
        *,
        backend_name: str | None = None,
    ) -> None:
        """Initialize GitHub integration.

        Args:
            username: Username for the calibration session
            chip_id: Target chip ID
            execution_id: Unique execution identifier
            project_id: Project owning the shared calibration state
            backend_name: Backend whose configuration files are synced; the
                deployment's default backend if None
        """
        self.username = username
        self.chip_id = chip_id
        self.execution_id = execution_id
        self.project_id = project_id
        self.backend_name = backend_name
        self.logger = get_run_logger()

    @staticmethod
    def check_credentials() -> bool:
        """Check if required GitHub credentials are configured.

        Returns:
            True if all required environment variables are set

        Environment Variables:
            GITHUB_USER: GitHub username
            GITHUB_TOKEN: GitHub personal access token
            CONFIG_REPO_URL: Repository URL for configuration files
        """
        return config_github_credentials_available()

    def pull_config(self, target_dir: str | None = None) -> str | None:
        """Pull latest configuration from GitHub repository.

        This method uses the existing pull_github task to fetch the latest
        configuration files from the repository. A backup of the current
        configuration is automatically created.

        Args:
            target_dir: Directory where config files will be updated.
                If None, uses the backend's configuration repository checkout.

        Returns:
            Commit SHA of the pulled configuration, or None if pull failed

        Example:
            ```python
            commit_id = integration.pull_config()
            if commit_id:
                print(f"Updated to commit: {commit_id}")
            ```
        """
        if target_dir is None:
            config_root = synced_config_root(self.backend_name)
            if config_root is None:
                self.logger.info("Backend does not sync configuration; skipping GitHub pull")
                return None
            target_dir = str(config_root)

        try:
            commit_id = pull_github(target_dir=target_dir)
            self.logger.info("Pulled config from GitHub: %s", commit_id)
            return str(commit_id) if commit_id else None
        except Exception as e:
            self.logger.warning("Failed to pull from GitHub: %s", e)
            return None

    def push_files(self, push_config: GitHubPushConfig) -> GitHubPushResultsDict:
        """Push calibration results to GitHub repository.

        The backend writes and selects the files of each type; every type is one commit.

        Args:
            push_config: Configuration specifying which files to push

        Returns:
            Dictionary mapping file types to commit SHAs or error messages

        Example:
            ```python
            config = GitHubPushConfig(
                enabled=True,
                file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS]
            )
            results = integration.push_files(config)
            # {"calib_note": "abc123def", "all_params": {"commit": "def456ghi", "files": [...]}}
            ```
        """
        results = GitHubPushResultsDict()
        config_sync = synced_config_capability(self.backend_name)
        config_root = None if config_sync is None else config_sync.synced_config_root()
        if config_sync is None or config_root is None:
            self.logger.info("Backend does not sync configuration; skipping GitHub push")
            return results
        pushed_any = False
        had_error = False

        for file_type in push_config.file_types:
            try:
                result: str | dict[str, Any]
                if file_type == ConfigFileType.CALIB_NOTE:
                    result = self._push_calib_note(push_config, config_sync, config_root)
                else:
                    # Exhaustive: the remaining member is ConfigFileType.ALL_PARAMS.
                    result = self._push_all_params(push_config, config_sync, config_root)

                results[file_type.value] = result
                if self._push_result_has_commit(result):
                    pushed_any = True
                if isinstance(result, dict) and "error" in result:
                    had_error = True
            except Exception as e:
                self.logger.exception("Failed to push %s", file_type.value)
                results[file_type.value] = f"Error: {e}"
                had_error = True

        if pushed_any and not had_error:
            sync_local_repo(push_config.branch, self.logger, config_root)

        return results

    @staticmethod
    def _push_result_has_commit(result: str | dict[str, Any]) -> bool:
        if isinstance(result, str):
            return result not in {NO_CHANGES, NO_FILES}
        commit = result.get("commit")
        return isinstance(commit, str) and commit not in {NO_CHANGES, NO_FILES}

    def _sync_files(
        self,
        config_sync: ConfigSyncCapability,
        config_root: Path,
        file_type: ConfigFileType,
        file_names: list[str] | None = None,
    ) -> list[tuple[str, str]]:
        """The ``(source_path, repo_subpath)`` pairs the backend selects for ``file_type``.

        Both name the file itself, not a symbolic link to it, so the push reads and writes
        exactly the file checked here.

        Raises:
            ValueError: A file is not a repository file below ``config_root``, or its name is
                not in ``file_names``.
        """
        paths = config_sync.files_for_sync(
            chip_id=self.chip_id,
            file_type=file_type.value,
            project_id=self.project_id,
            username=self.username,
            file_names=file_names,
        )
        allowed = None if file_names is None else {name.strip() for name in file_names}
        # Two links to one file are one push.
        subpaths = dict.fromkeys(repository_subpath(path, config_root) for path in paths)
        for subpath in subpaths:
            if allowed is not None and subpath.name not in allowed:
                msg = f"{subpath} is not one of the configured file names: {sorted(allowed)}"
                raise ValueError(msg)
        root = config_root.resolve()
        return [(str(root / subpath), subpath.as_posix()) for subpath in subpaths]

    def _push_calib_note(
        self, config: GitHubPushConfig, config_sync: ConfigSyncCapability, config_root: Path
    ) -> str:
        """Push the calibration note the backend writes to its checkout.

        Returns:
            Commit SHA, or ``"No files to commit"`` when the backend keeps no note file

        Raises:
            FileNotFoundError: The backend has no calibration note to push
        """

        files = self._sync_files(config_sync, config_root, ConfigFileType.CALIB_NOTE)
        if not files:
            self.logger.info("Backend has no calibration note file to push")
            return NO_FILES
        commit_message = (
            config.commit_message or f"Update calib_note.json from execution {self.execution_id}"
        )
        if len(files) == 1:
            [(source_path, repo_subpath)] = files
            commit_sha = push_github(
                source_path=source_path,
                repo_subpath=repo_subpath,
                commit_message=commit_message,
                branch=config.branch,
                sync_local=False,
            )
        else:
            commit_sha = push_github_batch(
                files=files, commit_message=commit_message, branch=config.branch, sync_local=False
            )

        self.logger.info("Pushed calibration note: %s", commit_sha)
        return str(commit_sha)

    def _push_all_params(
        self, config: GitHubPushConfig, config_sync: ConfigSyncCapability, config_root: Path
    ) -> dict[str, Any]:
        """Push the backend's parameter files in a single commit.

        ``config.params_file_names`` narrows the batch to an explicit allowlist.

        Returns:
            Dictionary with commit SHA and list of pushed files
        """

        try:
            files = self._sync_files(
                config_sync, config_root, ConfigFileType.ALL_PARAMS, config.params_file_names
            )
        except FileNotFoundError as e:
            self.logger.warning("Params files not found: %s", e)
            return {"error": str(e)}

        if not files:
            self.logger.info("No params files to push")
            return {"status": "No files to push"}

        commit_message = (
            config.commit_message or f"Update params from execution {self.execution_id}"
        )

        try:
            commit_sha = push_github_batch(
                files=files,
                commit_message=commit_message,
                branch=config.branch,
                sync_local=False,
            )
            file_names = [Path(repo_subpath).name for _, repo_subpath in files]
            self.logger.info("Pushed %s param files in single commit: %s", len(files), commit_sha)
            return {"commit": str(commit_sha), "files": file_names}
        except Exception as e:
            self.logger.exception("Failed to push params")
            return {"error": str(e)}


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
