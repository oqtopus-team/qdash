"""Tests for ExecutionRecord."""

from collections.abc import Callable

import pytest

from qdash.datamodel.execution import (
    TERMINAL_EXECUTION_STATUSES,
    ExecutionModel,
    ExecutionStatusModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import ParameterModel
from qdash.workflow.engine.execution.models import ExecutionNote
from qdash.workflow.engine.execution.record import ExecutionRecord


class MockExecutionRepository:
    """Mock repository for testing."""

    def __init__(self):
        self.saved_models: list[ExecutionModel] = []
        self.stored_model: ExecutionModel | None = None

    def save(self, execution: ExecutionModel) -> None:
        self.saved_models.append(execution)
        self.stored_model = execution

    def save_finished(self, execution: ExecutionModel) -> bool:
        was_open = (
            self.stored_model is None or self.stored_model.status not in TERMINAL_EXECUTION_STATUSES
        )
        self.save(execution)
        return was_open

    def find_by_id(self, execution_id: str) -> ExecutionModel | None:
        return self.stored_model

    def update_with_optimistic_lock(
        self,
        execution_id: str,
        update_func: Callable[[ExecutionModel], None],
        initial_model: ExecutionModel | None = None,
    ) -> ExecutionModel:
        if self.stored_model is None and initial_model:
            self.stored_model = initial_model

        if self.stored_model is None:
            raise ValueError(f"Execution {execution_id} not found")

        update_func(self.stored_model)

        return self.stored_model


class TestExecutionRecordCreation:
    """Test ExecutionRecord creation."""

    def test_create_with_minimal_args(self):
        """Test creating a record with minimal arguments."""
        mock_repo = MockExecutionRepository()

        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        assert record.execution_id == "exec-001"
        assert record.username == "test_user"
        assert record.chip_id == "chip_1"
        assert record.status == ExecutionStatusModel.SCHEDULED

    def test_create_with_all_args(self):
        """Test creating a record with all arguments."""
        mock_repo = MockExecutionRepository()

        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            name="Test Execution",
            tags=["tag1", "tag2"],
            note={"key": "value"},
            repository=mock_repo,
        )

        assert record.state_manager.name == "Test Execution"
        assert record.state_manager.tags == ["tag1", "tag2"]
        # note is now an ExecutionNote model with extra data in .extra
        assert record.state_manager.note.extra == {"key": "value"}


class TestExecutionRecordBackend:
    """The backend an execution runs on is stored with it."""

    def test_backend_is_saved_with_the_execution(self):
        mock_repo = MockExecutionRepository()

        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
            backend="qubex_emulator",
        )
        record.save()

        assert record.backend == "qubex_emulator"
        assert mock_repo.stored_model is not None
        assert mock_repo.stored_model.backend == "qubex_emulator"
        assert record.to_datamodel().backend == "qubex_emulator"

    def test_execution_without_a_backend_stores_none(self):
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=MockExecutionRepository(),
        )

        assert record.to_datamodel().backend is None

    def test_loaded_execution_keeps_its_backend(self):
        mock_repo = MockExecutionRepository()
        ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
            backend="qubex",
        ).save()

        loaded = ExecutionRecord.from_existing("exec-001", repository=mock_repo)

        assert loaded is not None
        assert loaded.backend == "qubex"
        assert loaded.to_datamodel().backend == "qubex"


class TestExecutionRecordLifecycle:
    """Test ExecutionRecord lifecycle methods."""

    def test_save_persists_to_repository(self):
        """Test save() persists to repository."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        result = record.save()

        assert result is record  # Returns self
        assert len(mock_repo.saved_models) == 1
        assert mock_repo.saved_models[0].execution_id == "exec-001"

    def test_start_updates_status_and_persists(self):
        """Test start() updates status and persists."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        result = record.start()

        assert result is record
        assert record.status == ExecutionStatusModel.RUNNING
        assert len(mock_repo.saved_models) == 1

    def test_complete_updates_status_and_persists(self):
        """Test complete() updates status and persists."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )
        record.start()

        result = record.complete()

        assert result is record
        assert record.status == ExecutionStatusModel.COMPLETED
        assert len(mock_repo.saved_models) == 2  # start + complete

    def test_fail_updates_status_and_persists(self):
        """Test fail() updates status and persists."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )
        record.start()

        result = record.fail()

        assert result is record
        assert record.status == ExecutionStatusModel.FAILED


class TestExecutionRecordMerge:
    """Test ExecutionRecord merge methods."""

    def test_merge_calib_data(self):
        """Test merging calibration data."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )
        record.save()

        calib_data = CalibDataModel(
            qubit={"0": {"freq": ParameterModel(value=5.0)}},
            coupling={},
        )
        result = record.merge_calib_data(calib_data)

        assert result is record
        assert "0" in record.calib_data.qubit


class TestExecutionRecordReload:
    """Test ExecutionRecord reload."""

    def test_reload_updates_state_from_repository(self):
        """Test reload updates state from repository."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )
        record.save()

        # Modify stored model directly
        assert mock_repo.stored_model is not None
        mock_repo.stored_model.status = ExecutionStatusModel.RUNNING

        result = record.reload()

        assert result is record
        assert record.status == ExecutionStatusModel.RUNNING

    def test_reload_raises_if_not_found(self):
        """Test reload raises if execution not found."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )
        # Don't save - stored_model will be None

        with pytest.raises(ValueError, match="not found"):
            record.reload()


class TestExecutionRecordFromExisting:
    """Test loading existing execution."""

    def test_from_existing_loads_model(self):
        """Test from_existing loads model from repository."""
        mock_repo = MockExecutionRepository()

        # Pre-populate repository
        mock_repo.stored_model = ExecutionModel(
            username="test_user",
            name="Test",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            note={},
            status=ExecutionStatusModel.RUNNING,
            tags=[],
            chip_id="chip_1",
            start_at=None,
            end_at=None,
            elapsed_time=None,
            message="",
            system_info=SystemInfoModel(),
        )

        record = ExecutionRecord.from_existing("exec-001", repository=mock_repo)

        assert record is not None
        assert record.execution_id == "exec-001"
        assert record.status == ExecutionStatusModel.RUNNING

    def test_from_existing_returns_none_if_not_found(self):
        """Test from_existing returns None if not found."""
        mock_repo = MockExecutionRepository()

        record = ExecutionRecord.from_existing("nonexistent", repository=mock_repo)

        assert record is None


class TestExecutionRecordProperties:
    """Test ExecutionRecord property accessors."""

    def test_property_accessors(self):
        """Test all property accessors work correctly."""
        from qdash.workflow.engine.execution.models import ExecutionNote

        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        assert record.execution_id == "exec-001"
        assert record.username == "test_user"
        assert record.chip_id == "chip_1"
        assert record.calib_data_path == "/tmp/calib"
        assert record.status == ExecutionStatusModel.SCHEDULED
        assert isinstance(record.calib_data, CalibDataModel)
        # note is now an ExecutionNote model
        assert isinstance(record.note, ExecutionNote)

    def test_note_setter(self):
        """Test note setter works."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        record.note = ExecutionNote(extra={"new_key": "new_value"})

        # Dict values are converted to ExecutionNote with data in .extra
        assert record.note.extra == {"new_key": "new_value"}

    def test_to_datamodel(self):
        """Test to_datamodel returns ExecutionModel."""
        mock_repo = MockExecutionRepository()
        record = ExecutionRecord.create(
            username="test_user",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip_1",
            repository=mock_repo,
        )

        model = record.to_datamodel()

        assert isinstance(model, ExecutionModel)
        assert model.execution_id == "exec-001"
