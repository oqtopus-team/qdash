"""Tests for the push_github tasks against a local bare configuration repository."""

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, PropertyMock, patch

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


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A remote whose configured branch, ``github.branch``, is ``calibration``."""
    remote = make_remote(tmp_path)
    use_remote(monkeypatch, remote, "calibration")
    return remote


@pytest.fixture
def run_logger(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    logger = MagicMock(spec=logging.Logger)
    monkeypatch.setattr("qdash.workflow.worker.tasks.push_github.get_run_logger", lambda: logger)
    return logger


def _local_checkout(remote: Path, path: Path, branch: str) -> Path:
    Repo.clone_from(remote.as_uri(), str(path), branch=branch).close()
    return path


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

    def test_resets_checkout_to_the_given_branch(self, tmp_path: Path, remote: Path):
        """The checkout matches origin/<branch>, not origin/main, and drops local edits."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        local = _local_checkout(remote, tmp_path / "local", "calibration")
        pushed = advance_remote(remote, "calibration", tmp_path / "other", "branch: pushed\n")
        (local / PARAMS).write_text("local edit\n", encoding="utf-8")

        with patch(
            "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
            return_value=local,
        ):
            _sync_local_repo("calibration", logger)

        with Repo(local) as repo:
            assert repo.head.commit.hexsha == pushed
            assert not repo.is_dirty()
        assert (local / PARAMS).read_text() == "branch: pushed\n"
        logger.info.assert_called_once()

    def test_explicit_path_overrides_default(self, tmp_path: Path, remote: Path):
        _sync_local_repo = self._import_sync()
        local = _local_checkout(remote, tmp_path / "local", "main")
        (local / PARAMS).write_text("local edit\n", encoding="utf-8")

        with patch(
            "qdash.workflow.worker.tasks.push_github._default_local_repo_path"
        ) as default_path:
            _sync_local_repo("main", MagicMock(spec=logging.Logger), local)

        default_path.assert_not_called()
        assert (local / PARAMS).read_text() == "branch: main\n"

    def test_git_error_is_logged_without_the_token(self, tmp_path: Path, remote: Path):
        """Should log a warning without raising, and never log the token."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        local = _local_checkout(remote, tmp_path / "local", "main")
        with Repo(local) as repo:
            repo.remotes.origin.set_url((tmp_path / f"missing-{TOKEN}.git").as_uri())

        _sync_local_repo("main", logger, local)

        logger.warning.assert_called_once()
        message = logger.warning.call_args[0][0] % logger.warning.call_args[0][1:]
        assert "Failed to sync" in message
        assert TOKEN not in message

    def test_handles_invalid_git_repository_error(self, tmp_path: Path):
        """Should log warning on InvalidGitRepositoryError without raising."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)
        (tmp_path / ".git").mkdir()

        _sync_local_repo("main", logger, tmp_path)

        logger.warning.assert_called_once()

    def test_handles_unexpected_error(self, tmp_path: Path):
        """Should log error on unexpected exceptions without raising."""
        _sync_local_repo = self._import_sync()
        logger = MagicMock(spec=logging.Logger)

        with patch(
            "qdash.workflow.worker.tasks.push_github.sync_local_checkout",
            side_effect=OSError("disk error"),
        ):
            _sync_local_repo("main", logger, tmp_path)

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

    def test_branch_defaults_to_workflow_github_branch(self):
        from qdash.workflow.service.github import GitHubPushConfig

        with patch(
            "qdash.workflow.service.github.ConfigLoader.load_workflow",
            return_value={"github": {"branch": "calibration"}},
        ):
            assert GitHubPushConfig().branch == "calibration"
        with patch("qdash.workflow.service.github.ConfigLoader.load_workflow", return_value={}):
            assert GitHubPushConfig().branch == "main"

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


class TestPushTasks:
    """push_github and push_github_batch against a local bare repository."""

    def test_push_github_writes_the_configured_branch(
        self, tmp_path: Path, remote: Path, run_logger: MagicMock
    ):
        from qdash.workflow.worker.tasks.push_github import NO_CHANGES, push_github

        main_before = remote_head(remote, "main")
        source = tmp_path / "params.yaml"
        source.write_text("branch: pushed\n", encoding="utf-8")

        sha = push_github(str(source), PARAMS, "Update params", sync_local=False)

        assert sha == remote_head(remote, "calibration")[:8]
        assert remote_file(remote, "calibration") == "branch: pushed\n"
        assert remote_head(remote, "main") == main_before
        with Repo(remote) as repo:
            message = str(repo.commit("calibration").message)
            assert repo.commit("calibration").author.name == "github-actions[bot]"
        assert "Update params" in message
        assert push_github(str(source), PARAMS, "Again", sync_local=False) == NO_CHANGES

    def test_push_github_syncs_the_local_checkout_after_push(
        self, tmp_path: Path, remote: Path, run_logger: MagicMock
    ):
        from qdash.workflow.worker.tasks.push_github import push_github

        local = _local_checkout(remote, tmp_path / "local", "calibration")
        (local / PARAMS).write_text("branch: pushed\n", encoding="utf-8")

        with patch(
            "qdash.workflow.worker.tasks.push_github._default_local_repo_path",
            return_value=local,
        ):
            sha = push_github(str(local / PARAMS), PARAMS, "Update params")

        with Repo(local) as repo:
            assert repo.head.commit.hexsha.startswith(sha)
            assert not repo.is_dirty()

    def test_push_github_batch_skips_missing_files_and_honors_explicit_branch(
        self, tmp_path: Path, remote: Path, run_logger: MagicMock
    ):
        from qdash.workflow.worker.tasks.push_github import push_github_batch

        source = tmp_path / "drag.yaml"
        source.write_text("drag: 1\n", encoding="utf-8")
        files = [(str(source), "chip/params/drag.yaml"), (str(tmp_path / "gone.yaml"), "x.yaml")]

        sha = push_github_batch(files, "Update params", branch="main", sync_local=False)

        assert sha == remote_head(remote, "main")[:8]
        assert remote_file(remote, "main", "chip/params/drag.yaml") == "drag: 1\n"
        assert remote_file(remote, "calibration") == "branch: calibration\n"
        run_logger.warning.assert_called_once()

    def test_push_github_batch_without_existing_files_does_not_clone(
        self, tmp_path: Path, remote: Path, run_logger: MagicMock
    ):
        from qdash.workflow.worker.tasks.push_github import push_github_batch

        with patch("qdash.common.infrastructure.config_github.Repo.clone_from") as clone:
            result = push_github_batch([(str(tmp_path / "gone.yaml"), "x.yaml")])

        assert result == "No files to commit"
        clone.assert_not_called()

    def test_push_github_rejects_paths_outside_the_repository(
        self, tmp_path: Path, remote: Path, run_logger: MagicMock
    ):
        from qdash.workflow.worker.tasks.push_github import push_github

        source = tmp_path / "params.yaml"
        source.write_text("x: 1\n", encoding="utf-8")

        with pytest.raises(RuntimeError, match="Invalid configuration repository path"):
            push_github(str(source), "../outside.yaml", sync_local=False)

    @pytest.mark.parametrize("batch", [False, True])
    def test_git_failure_does_not_leak_the_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_logger: MagicMock, batch: bool
    ):
        from qdash.workflow.worker.tasks.push_github import push_github, push_github_batch

        use_remote(monkeypatch, tmp_path, "calibration")
        monkeypatch.setenv("CONFIG_REPO_URL", "https://github.com/example/config.git")
        stderr = f"fatal: unable to access 'https://bot:{TOKEN}@github.com/example/config.git/'"

        def clone_from(*_args: object, **_kwargs: object) -> Repo:
            raise GitCommandError(["git", "clone"], 128, stderr)

        monkeypatch.setattr(Repo, "clone_from", clone_from)
        source = tmp_path / "params.yaml"
        source.write_text("x: 1\n", encoding="utf-8")

        def push() -> str:
            if batch:
                return push_github_batch([(str(source), PARAMS)])
            return push_github(str(source), PARAMS)

        with pytest.raises(RuntimeError, match="Git push failed") as error:
            push()

        assert TOKEN not in str(error.value)
        assert "https://***@github.com/example/config.git/" in str(error.value)
        assert error.value.__cause__ is None
