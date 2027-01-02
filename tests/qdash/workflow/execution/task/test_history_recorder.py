"""Tests for TaskHistoryRecorder."""

from unittest.mock import MagicMock

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder


class TestTaskHistoryRecorder:
    """Test TaskHistoryRecorder."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        return {
            "task_result_history": MagicMock(),
            "chip_history": MagicMock(),
        }

    @pytest.fixture
    def recorder(self, mock_repos):
        """Create a recorder with mock repositories."""
        return TaskHistoryRecorder(
            task_result_history_repo=mock_repos["task_result_history"],
            chip_history_repo=mock_repos["chip_history"],
        )

    @pytest.fixture
    def sample_task(self):
        """Create a sample task."""
        return QubitTaskModel(
            name="CheckRabi",
            qid="0",
            status=TaskStatusModel.COMPLETED,
        )

    @pytest.fixture
    def sample_execution_model(self):
        """Create a sample execution model."""
        return ExecutionModel(
            username="test",
            name="test-execution",
            execution_id="test-exec-001",
            chip_id="test-chip",
            calib_data_path="/tmp/calib",
            tags=[],
            note={},
            status=ExecutionStatusModel.RUNNING,
            start_at=None,
            end_at=None,
            elapsed_time=None,
            message="",
            system_info=SystemInfoModel(),
        )

    def test_record_task_result_calls_repo(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_task_result calls the repository."""
        recorder.record_task_result(sample_task, sample_execution_model)

        mock_repos["task_result_history"].save.assert_called_once_with(
            sample_task, sample_execution_model
        )

    def test_record_task_result_raises_on_error(
        self, recorder, mock_repos, sample_task, sample_execution_model
    ):
        """Test record_task_result raises on error."""
        mock_repos["task_result_history"].save.side_effect = Exception("DB Error")

        with pytest.raises(Exception, match="DB Error"):
            recorder.record_task_result(sample_task, sample_execution_model)

    def test_update_raw_data_path_sets_only_the_paths(self, recorder, mock_repos):
        recorder.update_raw_data_path(project_id="p", task_id="t", raw_data_path=["/raw/a.nc"])

        mock_repos["task_result_history"].update_raw_data_path.assert_called_once_with(
            project_id="p", task_id="t", raw_data_path=["/raw/a.nc"]
        )

    def test_update_raw_data_path_logs_a_storage_error(self, recorder, mock_repos, caplog):
        """The final record writes the paths again, so an early write never fails the task."""
        mock_repos["task_result_history"].update_raw_data_path.side_effect = Exception("DB down")

        recorder.update_raw_data_path(project_id="p", task_id="t", raw_data_path=["/raw/a.nc"])

        assert "Failed to persist raw data paths for task t" in caplog.text

    def test_create_chip_history_snapshot_calls_repo(self, recorder, mock_repos):
        """Test create_chip_history_snapshot calls the repository."""
        recorder.create_chip_history_snapshot("test-user")

        mock_repos["chip_history"].create_history.assert_called_once_with(
            username="test-user", chip_id=None, project_id=None
        )

    def test_default_repos_are_created(self):
        """Test that default repositories are created if not provided."""
        recorder = TaskHistoryRecorder()

        # Should not raise
        assert recorder.task_result_history_repo is not None
        assert recorder.chip_history_repo is not None
