"""GitHub integration for FlowSession - Pull/Push functionality.

This module provides GitHub integration for calibration workflows, allowing:
- Pull: Fetch latest configuration from GitHub repository
- Push: Upload calibration results (calib_note.json and parameter YAML files)
"""

from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from prefect import get_run_logger
from pydantic import BaseModel, Field

from qdash.common.config.loader import ConfigLoader
from qdash.common.infrastructure.config_github import (
    NO_CHANGES,
    NO_FILES,
    config_github_credentials_available,
    configured_branch,
)
from qdash.plugin_sdk.runtime import repository_subpath
from qdash.workflow.service._internal.github_tasks import (
    synced_config_capability,
    synced_config_root,
)
from qdash.workflow.service._internal.types import GitHubPushResultsDict

if TYPE_CHECKING:
    from qdash.plugin_sdk import ConfigSyncCapability


class ConfigFileType(Enum):
    """Configuration file types that can be pushed to GitHub.

    Attributes:
        CALIB_NOTE: The chip's calibration note, such as calibration/calib_note.json
        ALL_PARAMS: The chip's parameter files, such as every *.yaml file in params/
    """

    CALIB_NOTE = "calib_note"
    ALL_PARAMS = "all_params"


def _load_default_params_file_names() -> list[str] | None:
    """Load default params batch allowlist from QDash settings."""
    github_settings = ConfigLoader.load_workflow().get("github", {})
    if not isinstance(github_settings, dict):
        return None
    value = github_settings.get("params_file_names")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("workflow.github.params_file_names must be a list of strings")
    return cast("list[str]", value)


class GitHubPushConfig(BaseModel):
    """Configuration for GitHub push operations.

    Attributes:
        enabled: Whether to push to GitHub when a calibration step completes
        file_types: List of file types to push (default: [CALIB_NOTE, ALL_PARAMS])
        params_file_names: Optional allowlist for ALL_PARAMS, such as
            ["params.yaml", "drag.yaml"]. If omitted, defaults to
            workflow.github.params_file_names from QDash workflow config. If neither is
            configured, all *.yaml files are pushed.
        commit_message: Custom commit message (default: auto-generated)
        branch: Target branch (default: ``github.branch`` in workflow.yaml, else "main")

    Example:
        ```python
        config = GitHubPushConfig(
            enabled=True,
            file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS],
            commit_message="Update calibration results"
        )
        ```
    """

    enabled: bool = False
    file_types: list[ConfigFileType] = Field(
        default_factory=lambda: [ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS]
    )
    params_file_names: list[str] | None = Field(default_factory=_load_default_params_file_names)
    commit_message: str | None = None
    branch: str = Field(default_factory=configured_branch)

    model_config = {"frozen": False}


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
            from qdash.workflow.service._internal.github_tasks import pull_github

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
        results: GitHubPushResultsDict = {}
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
            from qdash.workflow.service._internal.github_tasks import sync_local_repo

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
        config_sync: "ConfigSyncCapability",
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
        self, config: GitHubPushConfig, config_sync: "ConfigSyncCapability", config_root: Path
    ) -> str:
        """Push the calibration note the backend writes to its checkout.

        Returns:
            Commit SHA, or ``"No files to commit"`` when the backend keeps no note file

        Raises:
            FileNotFoundError: The backend has no calibration note to push
        """
        from qdash.workflow.service._internal.github_tasks import push_github, push_github_batch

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
        self, config: GitHubPushConfig, config_sync: "ConfigSyncCapability", config_root: Path
    ) -> dict[str, Any]:
        """Push the backend's parameter files in a single commit.

        ``config.params_file_names`` narrows the batch to an explicit allowlist.

        Returns:
            Dictionary with commit SHA and list of pushed files
        """
        from qdash.workflow.service._internal.github_tasks import push_github_batch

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
