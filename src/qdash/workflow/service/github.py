"""GitHub integration for FlowSession - Pull/Push functionality.

This module provides GitHub integration for calibration workflows, allowing:
- Pull: Fetch latest configuration from GitHub repository
- Push: Upload calibration results (calib_note.json, props.yaml, etc.)

The implementation reuses existing push_props logic to maintain compatibility
with the established merge strategy for props.yaml files.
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
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.service._internal.types import GitHubPushResultsDict

if TYPE_CHECKING:
    from qdash.plugin_sdk import ConfigRepositoryLayout


class ConfigFileType(Enum):
    """Configuration file types that can be pushed to GitHub.

    Attributes:
        CALIB_NOTE: calibration/calib_note.json (simple copy)
        PROPS: params/props.yaml (uses ChipDocument merge logic)
        PARAMS: params/params.yaml (simple copy)
        ALL_PARAMS: All *.yaml files in params/ directory
    """

    CALIB_NOTE = "calib_note"
    PROPS = "props"
    PARAMS = "params"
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
        props_within_24hrs: For PROPS type, only include data from last 24 hours

    Example:
        ```python
        config = GitHubPushConfig(
            enabled=True,
            file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.PROPS],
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
    props_within_24hrs: bool = False

    model_config = {"frozen": False}


class GitHubIntegration:
    """GitHub integration handler for calibration workflows.

    This class manages GitHub operations for FlowSession, including:
    - Pulling latest configuration from repository
    - Pushing calibration results with proper merge logic

    The implementation reuses existing infrastructure:
    - pull_github task for config synchronization
    - push_props flow for props.yaml merge logic
    - push_github task for file uploads

    The files come from the backend's ``synced_config_layout()``. A backend
    without a layout, or whose ``supports_config_sync()`` is false, does not sync: :meth:`pull_config` returns ``None`` and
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
            file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.PROPS]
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

    def _layout_or_none(self) -> "ConfigRepositoryLayout | None":
        return backend_class(self.backend_name).synced_config_layout()

    @property
    def layout(self) -> "ConfigRepositoryLayout":
        """The backend's configuration repository files.

        Raises:
            RuntimeError: The backend does not sync configuration with GitHub.
        """
        layout = self._layout_or_none()
        if layout is None:
            label = self.backend_name if self.backend_name is not None else "default"
            msg = f"Backend {label!r} does not sync configuration with GitHub"
            raise RuntimeError(msg)
        return layout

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
            layout = self._layout_or_none()
            if layout is None:
                self.logger.info("Backend does not sync configuration; skipping GitHub pull")
                return None
            target_dir = str(layout.config_base)

        try:
            from qdash.workflow.worker.tasks.pull_github import pull_github

            commit_id = pull_github(target_dir=target_dir)
            self.logger.info("Pulled config from GitHub: %s", commit_id)
            return str(commit_id) if commit_id else None
        except Exception as e:
            self.logger.warning("Failed to pull from GitHub: %s", e)
            return None

    def push_files(self, push_config: GitHubPushConfig) -> GitHubPushResultsDict:
        """Push calibration results to GitHub repository.

        This method handles different file types with appropriate strategies:
        - CALIB_NOTE: Direct copy of calib_note.json
        - PROPS: Uses ChipDocument extraction and merge logic (existing implementation)
        - PARAMS: Direct copy of params.yaml
        - ALL_PARAMS: Copy all *.yaml files from params/ directory

        Args:
            push_config: Configuration specifying which files to push

        Returns:
            Dictionary mapping file types to commit SHAs or error messages

        Example:
            ```python
            config = GitHubPushConfig(
                enabled=True,
                file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.PROPS]
            )
            results = integration.push_files(config)
            # {"calib_note": "abc123def", "props": "def456ghi"}
            ```
        """
        results: GitHubPushResultsDict = {}
        layout = self._layout_or_none()
        if layout is None:
            self.logger.info("Backend does not sync configuration; skipping GitHub push")
            return results
        pushed_any = False
        had_error = False

        for file_type in push_config.file_types:
            try:
                result: str | dict[str, Any]
                if file_type == ConfigFileType.CALIB_NOTE:
                    result = self._push_calib_note(push_config)
                elif file_type == ConfigFileType.PROPS:
                    result = self._push_props(push_config)
                elif file_type == ConfigFileType.PARAMS:
                    result = self._push_params_file(push_config)
                else:
                    # Exhaustive: the remaining member is ConfigFileType.ALL_PARAMS.
                    result = self._push_all_params(push_config)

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
            from qdash.workflow.worker.tasks.push_github import _sync_local_repo

            _sync_local_repo(push_config.branch, self.logger, layout.config_base)

        return results

    @staticmethod
    def _push_result_has_commit(result: str | dict[str, Any]) -> bool:
        if isinstance(result, str):
            return result not in {NO_CHANGES, NO_FILES}
        commit = result.get("commit")
        return isinstance(commit, str) and commit not in {NO_CHANGES, NO_FILES}

    def _push_calib_note(self, config: GitHubPushConfig) -> str:
        """Push calib_note.json (fetch master note from MongoDB and write to config dir).

        This method:
        1. Fetches the master calibration note from MongoDB (task_id="master")
        2. Writes it to the chip's calibration directory (calib_note.json)
        3. Pushes to GitHub

        Args:
            config: Push configuration

        Returns:
            Commit SHA

        Raises:
            FileNotFoundError: If no master calibration note exists in MongoDB
        """
        import json

        from qdash.repository import MongoCalibrationNoteRepository
        from qdash.workflow.worker.tasks.push_github import push_github

        # 1. Fetch master note from MongoDB
        repo = MongoCalibrationNoteRepository()
        has_project = self.project_id is not None and self.project_id != ""
        latest_note = repo.find_latest_master(
            chip_id=self.chip_id,
            project_id=self.project_id,
            username=None if has_project else self.username,
        )

        if latest_note is None:
            scope = f"project {self.project_id}" if has_project else f"user {self.username}"
            msg = f"No master calibration note found in MongoDB for {scope}"
            raise FileNotFoundError(msg)

        master_note = latest_note.note

        # 2. Write to calibration/calib_note.json
        calib_note_path = self.layout.calib_note_json(self.chip_id)
        calib_note_path.parent.mkdir(parents=True, exist_ok=True)

        source_path = str(calib_note_path)
        with Path(source_path).open("w", encoding="utf-8") as f:
            json.dump(master_note, f, indent=4, ensure_ascii=False, sort_keys=True)

        self.logger.info("Wrote master note to %s", source_path)

        # 3. Push to GitHub
        repo_subpath = f"{self.chip_id}/calibration/calib_note.json"
        commit_message = (
            config.commit_message or f"Update calib_note.json from execution {self.execution_id}"
        )

        commit_sha = push_github(
            source_path=source_path,
            repo_subpath=repo_subpath,
            commit_message=commit_message,
            branch=config.branch,
            sync_local=False,
        )

        self.logger.info("Pushed calib_note.json: %s", commit_sha)
        return str(commit_sha)

    def _push_props(self, config: GitHubPushConfig) -> str:
        """Push props.yaml using existing merge logic.

        This method reuses the existing push_props implementation which:
        1. Extracts chip properties from ChipDocument
        2. Merges with existing props.yaml using ruamel.yaml (preserves comments)
        3. Applies proper formatting (scientific notation, fidelity checks)
        4. Pushes to GitHub

        Args:
            config: Push configuration

        Returns:
            Commit SHA
        """
        from qdash.workflow.worker.flows.push_props.create_props import create_chip_properties
        from qdash.workflow.worker.tasks.push_github import push_github

        source_path = str(self.layout.props_yaml(self.chip_id))
        repo_subpath = f"{self.chip_id}/params/props.yaml"

        # Use existing implementation to generate/merge props.yaml from ChipDocument
        create_chip_properties(
            username=self.username,
            source_path=source_path,
            target_path=source_path,
            chip_id=self.chip_id,
            project_id=self.project_id,
            backend_name=self.backend_name,
        )

        commit_message = (
            config.commit_message or f"Update props.yaml from execution {self.execution_id}"
        )

        commit_sha = push_github(
            source_path=source_path,
            repo_subpath=repo_subpath,
            commit_message=commit_message,
            branch=config.branch,
            sync_local=False,
        )

        self.logger.info("Pushed props.yaml: %s", commit_sha)
        return str(commit_sha)

    def _push_params_file(self, config: GitHubPushConfig) -> str:
        """Push params.yaml (simple copy).

        Args:
            config: Push configuration

        Returns:
            Commit SHA

        Raises:
            FileNotFoundError: If params.yaml does not exist
        """
        from qdash.workflow.worker.tasks.push_github import push_github

        source_path = str(self.layout.params_yaml(self.chip_id))
        repo_subpath = f"{self.chip_id}/params/params.yaml"

        if not Path(source_path).exists():
            msg = f"params.yaml not found: {source_path}"
            raise FileNotFoundError(msg)

        commit_message = (
            config.commit_message or f"Update params.yaml from execution {self.execution_id}"
        )

        commit_sha = push_github(
            source_path=source_path,
            repo_subpath=repo_subpath,
            commit_message=commit_message,
            branch=config.branch,
            sync_local=False,
        )

        self.logger.info("Pushed params.yaml: %s", commit_sha)
        return str(commit_sha)

    def _push_all_params(self, config: GitHubPushConfig) -> dict[str, Any]:
        """Push configured yaml files in params directory in a single commit.

        Args:
            config: Push configuration

        Returns:
            Dictionary with commit SHA and list of pushed files
        """
        from qdash.workflow.worker.tasks.push_github import push_github_batch

        params_dir = self.layout.params_dir(self.chip_id)

        if not params_dir.exists():
            self.logger.warning("Params directory not found: %s", params_dir)
            return {"error": f"Directory not found: {params_dir}"}

        # Collect yaml files. By default this preserves the historical ALL_PARAMS
        # behavior; params_file_names narrows the batch to an explicit allowlist.
        files: list[tuple[str, str]] = []
        yaml_files = self._select_param_yaml_files(params_dir, config.params_file_names)
        for yaml_file in yaml_files:
            source_path = str(yaml_file)
            repo_subpath = f"{self.chip_id}/params/{yaml_file.name}"
            files.append((source_path, repo_subpath))

        if not files:
            self.logger.info("No yaml files found in params directory")
            return {"status": "No files to push"}

        # Push all files in single commit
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
            file_names = [Path(f[0]).name for f in files]
            self.logger.info("Pushed %s param files in single commit: %s", len(files), commit_sha)
            return {"commit": str(commit_sha), "files": file_names}
        except Exception as e:
            self.logger.exception("Failed to push params")
            return {"error": str(e)}

    def _select_param_yaml_files(
        self,
        params_dir: Path,
        params_file_names: list[str] | None,
    ) -> list[Path]:
        """Select params YAML files to push, optionally constrained by filename."""
        if params_file_names is None:
            return sorted(params_dir.glob("*.yaml"))

        files: list[Path] = []
        seen: set[str] = set()
        for file_name in params_file_names:
            normalized = file_name.strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            path = Path(normalized)
            if path.name != normalized or path.suffix != ".yaml":
                raise ValueError(f"Invalid params file name: {file_name!r}")
            yaml_file = params_dir / normalized
            if yaml_file.exists():
                files.append(yaml_file)
            else:
                self.logger.warning("Configured params file not found, skipping: %s", yaml_file)
        return files
