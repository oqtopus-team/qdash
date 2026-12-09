"""Tests for push_github module, focusing on _sync_local_repo."""

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError


class TestSyncLocalRepo:
    """Tests for _sync_local_repo function."""

    def _import_sync(self):
        from qdash.workflow.worker.tasks.push_github import _sync_local_repo

        return _sync_local_repo

    def test_skips_when_no_git_dir(self, tmp_path: Path):
        """Should return immediately if .git directory does not exist."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)

        with patch(
            "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
            return_value=tmp_path,
        ):
            _sync_local_repo("main", logger)

        logger.info.assert_not_called()
        logger.warning.assert_not_called()
        logger.error.assert_not_called()
        logger.exception.assert_not_called()

    def test_calls_fetch_and_reset(self, tmp_path: Path):
        """Should fetch and reset --hard when .git exists."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)

        # Create a bare .git directory to pass the exists() check
        (tmp_path / ".git").mkdir()

        mock_repo = MagicMock(spec=Repo)
        with (
            patch(
                "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
                return_value=tmp_path,
            ),
            patch("qdash.workflow.worker.tasks.push_github.Repo", return_value=mock_repo),
        ):
            _sync_local_repo("main", logger)

        mock_repo.remotes.origin.fetch.assert_called_once()
        mock_repo.git.reset.assert_called_once_with("--hard", "origin/main")
        logger.info.assert_called_once()

    def test_uses_correct_branch(self, tmp_path: Path):
        """Should reset to the specified branch, not always 'main'."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        (tmp_path / ".git").mkdir()

        mock_repo = MagicMock(spec=Repo)
        with (
            patch(
                "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
                return_value=tmp_path,
            ),
            patch("qdash.workflow.worker.tasks.push_github.Repo", return_value=mock_repo),
        ):
            _sync_local_repo("develop", logger)

        mock_repo.git.reset.assert_called_once_with("--hard", "origin/develop")

    def test_handles_git_command_error(self, tmp_path: Path):
        """Should log warning on GitCommandError without raising."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        (tmp_path / ".git").mkdir()

        mock_repo = MagicMock(spec=Repo)
        mock_repo.remotes.origin.fetch.side_effect = GitCommandError("fetch", "network error")

        with (
            patch(
                "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
                return_value=tmp_path,
            ),
            patch("qdash.workflow.worker.tasks.push_github.Repo", return_value=mock_repo),
        ):
            _sync_local_repo("main", logger)

        logger.warning.assert_called_once()
        assert "Failed to sync" in logger.warning.call_args[0][0]

    def test_handles_invalid_git_repository_error(self, tmp_path: Path):
        """Should log warning on InvalidGitRepositoryError without raising."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        (tmp_path / ".git").mkdir()

        with (
            patch(
                "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
                return_value=tmp_path,
            ),
            patch(
                "qdash.workflow.worker.tasks.push_github.Repo",
                side_effect=InvalidGitRepositoryError("bad repo"),
            ),
        ):
            _sync_local_repo("main", logger)

        logger.warning.assert_called_once()

    def test_handles_unexpected_error(self, tmp_path: Path):
        """Should log error on unexpected exceptions without raising."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        (tmp_path / ".git").mkdir()

        with (
            patch(
                "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
                return_value=tmp_path,
            ),
            patch(
                "qdash.workflow.worker.tasks.push_github.Repo",
                side_effect=OSError("disk error"),
            ),
        ):
            _sync_local_repo("main", logger)

        logger.exception.assert_called_once()
        assert "Unexpected error" in logger.exception.call_args[0][0]


class TestGitHubPushConfigDefaults:
    """Tests for GitHubPushConfig default file_types."""

    def test_default_includes_all_params(self):
        """Default file_types should include both CALIB_NOTE and ALL_PARAMS."""
        from qdash.workflow.service.github import ConfigFileType, GitHubPushConfig

        config = GitHubPushConfig()
        assert ConfigFileType.CALIB_NOTE in config.file_types
        assert ConfigFileType.ALL_PARAMS in config.file_types

    def test_explicit_file_types_override_default(self):
        """Explicit file_types should override the default."""
        from qdash.workflow.service.github import ConfigFileType, GitHubPushConfig

        config = GitHubPushConfig(file_types=[ConfigFileType.PROPS])
        assert config.file_types == [ConfigFileType.PROPS]

    def test_params_file_names_defaults_to_none(self):
        """Default params_file_names keeps the historical all-yaml behavior."""
        from qdash.workflow.service.github import GitHubPushConfig

        with patch("qdash.workflow.service.github.ConfigLoader.load_workflow", return_value={}):
            config = GitHubPushConfig()
        assert config.params_file_names is None

    def test_params_file_names_loads_from_qdash_settings(self):
        """Default params_file_names can be managed in QDash settings."""
        from qdash.workflow.service.github import GitHubPushConfig

        with patch(
            "qdash.workflow.service.github.ConfigLoader.load_workflow",
            return_value={"github": {"params_file_names": ["params.yaml"]}},
        ):
            config = GitHubPushConfig()

        assert config.params_file_names == ["params.yaml"]

    def test_explicit_params_file_names_overrides_qdash_settings(self):
        """An explicit config value should override the QDash settings default."""
        from qdash.workflow.service.github import GitHubPushConfig

        with patch(
            "qdash.workflow.service.github.ConfigLoader.load_workflow",
            return_value={"github": {"params_file_names": ["params.yaml"]}},
        ):
            config = GitHubPushConfig(params_file_names=["drag.yaml"])

        assert config.params_file_names == ["drag.yaml"]

    def test_invalid_qdash_settings_params_file_names_raises(self):
        """Invalid QDash settings should fail during GitHubPushConfig creation."""
        from qdash.workflow.service.github import GitHubPushConfig

        with (
            patch(
                "qdash.workflow.service.github.ConfigLoader.load_workflow",
                return_value={"github": {"params_file_names": "params.yaml"}},
            ),
            pytest.raises(ValueError, match=r"workflow\.github\.params_file_names"),
        ):
            GitHubPushConfig()


class TestGitHubIntegrationPushFilesSync:
    """Tests for deferred local repo sync during grouped GitHub pushes."""

    def _make_integration(self):
        from qdash.workflow.service.github import GitHubIntegration

        integration = GitHubIntegration.__new__(GitHubIntegration)
        integration.backend_name = "qubex"
        integration.logger = MagicMock()
        return integration

    def _make_config(self):
        from qdash.workflow.service.github import ConfigFileType, GitHubPushConfig

        with patch("qdash.workflow.service.github.ConfigLoader.load_workflow", return_value={}):
            return GitHubPushConfig(
                file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS],
                branch="develop",
            )

    def test_syncs_local_repo_once_after_all_pushes_succeed(self):
        """Grouped pushes should not reset local files between calib_note and params."""
        from qdash.workflow.service.github import GitHubIntegration

        integration = self._make_integration()
        config = self._make_config()

        with (
            patch.object(GitHubIntegration, "_push_calib_note", return_value="abc12345"),
            patch.object(
                GitHubIntegration,
                "_push_all_params",
                return_value={"commit": "def67890", "files": ["params.yaml"]},
            ),
            patch.object(GitHubIntegration, "_push_props"),
            patch.object(GitHubIntegration, "_push_params_file"),
            patch("qdash.workflow.worker.tasks.push_github._sync_local_repo") as sync_local,
        ):
            result = integration.push_files(config)

        assert result == {
            "calib_note": "abc12345",
            "all_params": {"commit": "def67890", "files": ["params.yaml"]},
        }
        sync_local.assert_called_once_with(
            "develop", integration.logger, integration.layout.config_base
        )

    def test_does_not_sync_local_repo_when_later_push_fails(self):
        """Do not discard local params changes when a grouped push reports an error."""
        from qdash.workflow.service.github import GitHubIntegration

        integration = self._make_integration()
        config = self._make_config()

        with (
            patch.object(GitHubIntegration, "_push_calib_note", return_value="abc12345"),
            patch.object(
                GitHubIntegration,
                "_push_all_params",
                return_value={"error": "push failed"},
            ),
            patch.object(GitHubIntegration, "_push_props"),
            patch.object(GitHubIntegration, "_push_params_file"),
            patch("qdash.workflow.worker.tasks.push_github._sync_local_repo") as sync_local,
        ):
            result = integration.push_files(config)

        assert result["calib_note"] == "abc12345"
        assert result["all_params"] == {"error": "push failed"}
        sync_local.assert_not_called()

    def test_push_calib_note_reads_latest_note_from_project_across_users(self, tmp_path: Path):
        """A later actor must publish the project's shared note, not their own stale note."""
        from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig

        integration = GitHubIntegration.__new__(GitHubIntegration)
        integration.username = "bob"
        integration.chip_id = "chip-1"
        integration.execution_id = "20260819-001"
        integration.project_id = "proj-1"
        integration.backend_name = "qubex"
        integration.logger = MagicMock()
        note_repo = MagicMock()
        note_repo.find_latest_master.return_value = SimpleNamespace(note={"actor": "alice"})
        paths = SimpleNamespace(calib_note_json=lambda _chip_id: tmp_path / "calib_note.json")

        with (
            patch(
                "qdash.repository.MongoCalibrationNoteRepository",
                return_value=note_repo,
            ),
            patch.object(
                GitHubIntegration, "layout", new_callable=PropertyMock, return_value=paths
            ),
            patch(
                "qdash.workflow.worker.tasks.push_github.push_github",
                return_value="abc123",
            ),
        ):
            config = cast(
                "GitHubPushConfig",
                SimpleNamespace(commit_message=None, branch="develop"),
            )
            result = integration._push_calib_note(config)

        assert result == "abc123"
        note_repo.find_latest_master.assert_called_once_with(
            chip_id="chip-1", project_id="proj-1", username=None
        )
        assert '"actor": "alice"' in (tmp_path / "calib_note.json").read_text()

    def test_push_props_uses_session_project(self, tmp_path: Path):
        """Properties must be generated from the session's non-default project."""
        from qdash.workflow.service.github import GitHubIntegration, GitHubPushConfig

        integration = GitHubIntegration.__new__(GitHubIntegration)
        integration.username = "bob"
        integration.chip_id = "chip-1"
        integration.execution_id = "20260819-001"
        integration.project_id = "shared-project"
        integration.backend_name = "qubex"
        integration.logger = MagicMock()
        paths = SimpleNamespace(props_yaml=lambda _chip_id: tmp_path / "props.yaml")

        with (
            patch.object(
                GitHubIntegration, "layout", new_callable=PropertyMock, return_value=paths
            ),
            patch(
                "qdash.workflow.worker.flows.push_props.create_props.create_chip_properties"
            ) as create_properties,
            patch(
                "qdash.workflow.worker.tasks.push_github.push_github",
                return_value="abc123",
            ),
        ):
            config = cast(
                "GitHubPushConfig",
                SimpleNamespace(commit_message=None, branch="develop"),
            )
            result = integration._push_props(config)

        assert result == "abc123"
        create_properties.assert_called_once_with(
            username="bob",
            source_path=str(tmp_path / "props.yaml"),
            target_path=str(tmp_path / "props.yaml"),
            chip_id="chip-1",
            project_id="shared-project",
            backend_name="qubex",
        )

    def test_does_not_sync_local_repo_when_nothing_changed(self):
        """No-op grouped pushes do not need to reset the local repository."""
        from qdash.workflow.service.github import GitHubIntegration

        integration = self._make_integration()
        config = self._make_config()

        with (
            patch.object(
                GitHubIntegration,
                "_push_calib_note",
                return_value="No changes to commit",
            ),
            patch.object(
                GitHubIntegration,
                "_push_all_params",
                return_value={
                    "commit": "No changes to commit",
                    "files": ["params.yaml"],
                },
            ),
            patch.object(GitHubIntegration, "_push_props"),
            patch.object(GitHubIntegration, "_push_params_file"),
            patch("qdash.workflow.worker.tasks.push_github._sync_local_repo") as sync_local,
        ):
            integration.push_files(config)

        sync_local.assert_not_called()


class TestSelectParamYamlFiles:
    """Tests for selecting params YAML files for ALL_PARAMS batch pushes."""

    def _make_integration(self):
        from qdash.workflow.service.github import GitHubIntegration

        integration = GitHubIntegration.__new__(GitHubIntegration)
        integration.backend_name = "qubex"
        integration.logger = MagicMock()
        return integration

    def test_selects_all_yaml_files_by_default(self, tmp_path: Path):
        """Should preserve ALL_PARAMS behavior when no allowlist is configured."""
        integration = self._make_integration()
        (tmp_path / "params.yaml").write_text("a: 1")
        (tmp_path / "drag.yaml").write_text("a: 2")
        (tmp_path / "README.md").write_text("ignored")

        files = integration._select_param_yaml_files(tmp_path, None)

        assert [path.name for path in files] == ["drag.yaml", "params.yaml"]

    def test_selects_configured_yaml_files(self, tmp_path: Path):
        """Should only include configured params file names."""
        integration = self._make_integration()
        (tmp_path / "params.yaml").write_text("a: 1")
        (tmp_path / "drag.yaml").write_text("a: 2")

        files = integration._select_param_yaml_files(tmp_path, ["params.yaml"])

        assert [path.name for path in files] == ["params.yaml"]

    def test_skips_missing_configured_files(self, tmp_path: Path):
        """Missing allowlisted files should not fail the whole batch."""
        integration = self._make_integration()
        (tmp_path / "params.yaml").write_text("a: 1")

        files = integration._select_param_yaml_files(tmp_path, ["params.yaml", "drag.yaml"])

        assert [path.name for path in files] == ["params.yaml"]
        integration.logger.warning.assert_called_once()

    def test_rejects_subpaths(self, tmp_path: Path):
        """Only simple file names are allowed in the params allowlist."""
        integration = self._make_integration()

        with pytest.raises(ValueError, match="Invalid params file name"):
            integration._select_param_yaml_files(tmp_path, ["nested/params.yaml"])

    def test_rejects_non_yaml_files(self, tmp_path: Path):
        """Only .yaml files are valid params batch targets."""
        integration = self._make_integration()

        with pytest.raises(ValueError, match="Invalid params file name"):
            integration._select_param_yaml_files(tmp_path, ["params.yml"])


class TestPushHelpers:
    """Tests for the clone URL and commit helpers shared by both push tasks."""

    def test_authenticated_repo_url_embeds_credentials(self, monkeypatch: pytest.MonkeyPatch):
        from qdash.workflow.worker.tasks.push_github import _authenticated_repo_url

        monkeypatch.setenv("GITHUB_USER", "bot")
        monkeypatch.setenv("GITHUB_TOKEN", "token")
        monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/org/config.git")

        assert _authenticated_repo_url() == "https://bot:token@github.com/org/config.git"

    def test_authenticated_repo_url_requires_all_variables(self, monkeypatch: pytest.MonkeyPatch):
        from qdash.workflow.worker.tasks.push_github import _authenticated_repo_url

        monkeypatch.setenv("GITHUB_USER", "bot")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/org/config.git")

        with pytest.raises(RuntimeError, match="Missing required environment variables"):
            _authenticated_repo_url()

    def test_commit_and_push_skips_unchanged_index(self):
        from qdash.workflow.worker.tasks.push_github import NO_CHANGES, _commit_and_push

        repo = MagicMock()
        repo.index.diff.return_value = []
        logger = MagicMock(spec=logging.Logger)

        with patch("qdash.workflow.worker.tasks.push_github._sync_local_repo") as sync:
            assert _commit_and_push(repo, "msg", "main", True, logger) == NO_CHANGES

        repo.index.commit.assert_not_called()
        repo.remotes.origin.push.assert_not_called()
        sync.assert_not_called()

    @pytest.mark.parametrize("sync_local", [True, False])
    def test_commit_and_push_commits_pushes_and_syncs(self, sync_local: bool):
        from qdash.workflow.worker.tasks.push_github import _commit_and_push

        repo = MagicMock()
        repo.index.diff.return_value = ["changed"]
        repo.head.commit.hexsha = "0123456789abcdef"
        logger = MagicMock(spec=logging.Logger)

        with patch("qdash.workflow.worker.tasks.push_github._sync_local_repo") as sync:
            sha = _commit_and_push(repo, "msg", "develop", sync_local, logger)

        assert sha == "01234567"
        repo.git.config.assert_any_call("user.name", "github-actions[bot]")
        repo.index.commit.assert_called_once()
        repo.remotes.origin.push.assert_called_once()
        if sync_local:
            sync.assert_called_once_with("develop", logger)
        else:
            sync.assert_not_called()
