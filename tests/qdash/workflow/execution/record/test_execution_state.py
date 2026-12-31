"""Tests for ExecutionState."""

from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import ParameterModel
from qdash.workflow.execution.record.models import ExecutionNote
from qdash.workflow.execution.record.state import (
    ExecutionState,
)


class TestExecutionStateInit:
    """Test ExecutionState initialization."""

    def test_init_with_defaults(self):
        """Test initialization with default values."""
        state = ExecutionState(
            execution_id="exec-001",
        )

        assert state.execution_id == "exec-001"
        assert state.status == ExecutionStatusModel.SCHEDULED
        assert state.calib_data.qubit == {}
        assert state.calib_data.coupling == {}

    def test_defaults_are_fresh_per_instance(self):
        """Mutable defaults and creation timestamps are not shared or frozen at import."""
        created_after = now()
        first = ExecutionState()
        second = ExecutionState()

        assert second.system_info.created_at >= created_after
        assert first.system_info is not second.system_info
        assert first.note is not second.note
        assert first.tags is not second.tags
        assert first.calib_data is not second.calib_data

        first.tags.append("mutated")
        first.calib_data.qubit["0"] = {}
        assert second.tags == []
        assert second.calib_data.qubit == {}

    def test_cancel_sets_cancelled_status(self):
        state = ExecutionState(execution_id="exec-001").start()

        state.cancel()

        assert state.status == ExecutionStatusModel.CANCELLED
        assert state.end_at is not None
        assert state.elapsed_time is not None

    def test_init_with_all_fields(self):
        """Test initialization with all fields provided."""
        state = ExecutionState(
            username="test_user",
            name="Test Execution",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            note=ExecutionNote(extra={"key": "value"}),
            tags=["tag1", "tag2"],
            chip_id="chip-001",
        )

        assert state.username == "test_user"
        assert state.name == "Test Execution"
        assert state.execution_id == "exec-001"
        assert state.calib_data_path == "/tmp/calib"
        # note is converted to ExecutionNote, dict values go to .extra
        assert state.note.extra == {"key": "value"}
        assert state.tags == ["tag1", "tag2"]
        assert state.chip_id == "chip-001"


class TestExecutionLifecycle:
    """Test execution lifecycle transitions."""

    def test_start_sets_running_status(self):
        """Test start() sets status to RUNNING."""
        state = ExecutionState(execution_id="exec-001")

        result = state.start()

        assert result is state  # Returns self for chaining
        assert state.status == ExecutionStatusModel.RUNNING
        assert state.start_at != ""

    def test_complete_sets_completed_status(self):
        """Test complete() sets status to COMPLETED."""
        state = ExecutionState(execution_id="exec-001")
        state.start()

        result = state.complete()

        assert result is state
        assert state.status == ExecutionStatusModel.COMPLETED
        assert state.end_at != ""
        assert state.elapsed_time != ""

    def test_fail_sets_failed_status(self):
        """Test fail() sets status to FAILED."""
        state = ExecutionState(execution_id="exec-001")
        state.start()

        result = state.fail()

        assert result is state
        assert state.status == ExecutionStatusModel.FAILED
        assert state.end_at != ""
        assert state.elapsed_time != ""

    def test_update_status_changes_status(self):
        """Test update_status() changes status to specified value."""
        state = ExecutionState(execution_id="exec-001")

        state.update_status(ExecutionStatusModel.RUNNING)
        assert state.status == ExecutionStatusModel.RUNNING

        state.update_status(ExecutionStatusModel.COMPLETED)
        assert state.status == ExecutionStatusModel.COMPLETED


class TestCalibDataMerging:
    """Test calibration data merging functionality."""

    def test_merge_calib_data_adds_qubit_data(self):
        """Test merging qubit calibration data."""
        state = ExecutionState(execution_id="exec-001")
        calib_data = CalibDataModel(
            qubit={"0": {"freq": ParameterModel(value=5.0)}},
            coupling={},
        )

        state.merge_calib_data(calib_data)

        assert "0" in state.calib_data.qubit
        assert "freq" in state.calib_data.qubit["0"]

    def test_merge_calib_data_adds_coupling_data(self):
        """Test merging coupling calibration data."""
        state = ExecutionState(execution_id="exec-001")
        calib_data = CalibDataModel(
            qubit={},
            coupling={"0-1": {"cr_amp": ParameterModel(value=0.5)}},
        )

        state.merge_calib_data(calib_data)

        assert "0-1" in state.calib_data.coupling
        assert "cr_amp" in state.calib_data.coupling["0-1"]

    def test_merge_calib_data_updates_existing(self):
        """Test merging updates existing calibration data."""
        state = ExecutionState(execution_id="exec-001")

        # First merge
        calib_data1 = CalibDataModel(
            qubit={"0": {"freq": ParameterModel(value=5.0)}},
            coupling={},
        )
        state.merge_calib_data(calib_data1)

        # Second merge - same qid, different param
        calib_data2 = CalibDataModel(
            qubit={"0": {"t1": ParameterModel(value=100.0)}},
            coupling={},
        )
        state.merge_calib_data(calib_data2)

        assert "freq" in state.calib_data.qubit["0"]
        assert "t1" in state.calib_data.qubit["0"]


class TestDatamodelConversion:
    """Test conversion to/from ExecutionModel."""

    def test_to_datamodel_returns_execution_model(self):
        """Test converting to ExecutionModel."""
        state = ExecutionState(
            username="test_user",
            name="Test Execution",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip-001",
        )

        model = state.to_datamodel()

        assert model.username == "test_user"
        assert model.name == "Test Execution"
        assert model.execution_id == "exec-001"
        assert model.calib_data_path == "/tmp/calib"
        assert model.chip_id == "chip-001"

    def test_from_datamodel_creates_state(self):
        """Test creating the state from ExecutionModel."""
        from qdash.datamodel.execution import ExecutionModel

        model = ExecutionModel(
            username="test_user",
            name="Test Execution",
            execution_id="exec-001",
            calib_data_path="/tmp/calib",
            chip_id="chip-001",
            note={},
            status=ExecutionStatusModel.RUNNING,
            tags=[],
            start_at=None,
            end_at=None,
            elapsed_time=None,
            message="",
            system_info=SystemInfoModel(),
        )

        state = ExecutionState.from_datamodel(model)

        assert state.username == "test_user"
        assert state.name == "Test Execution"
        assert state.execution_id == "exec-001"
        assert state.status == ExecutionStatusModel.RUNNING


class TestParameterRetrieval:
    """Test parameter retrieval methods."""

    def test_get_qubit_parameter_found(self):
        """Test getting an existing qubit parameter."""
        state = ExecutionState(execution_id="exec-001")
        calib_data = CalibDataModel(
            qubit={"0": {"freq": ParameterModel(value=5.0)}},
            coupling={},
        )
        state.merge_calib_data(calib_data)

        result = state.get_qubit_parameter("0", "freq")
        assert result == 5.0

    def test_get_qubit_parameter_not_found(self):
        """Test getting a non-existent qubit parameter."""
        state = ExecutionState(execution_id="exec-001")

        result = state.get_qubit_parameter("0", "freq")
        assert result is None

    def test_get_qubit_parameter_unknown_qid(self):
        """Test getting parameter for unknown qubit."""
        state = ExecutionState(execution_id="exec-001")
        calib_data = CalibDataModel(
            qubit={"0": {"freq": ParameterModel(value=5.0)}},
            coupling={},
        )
        state.merge_calib_data(calib_data)

        result = state.get_qubit_parameter("1", "freq")
        assert result is None

    def test_get_coupling_parameter_found(self):
        """Test getting an existing coupling parameter."""
        state = ExecutionState(execution_id="exec-001")
        calib_data = CalibDataModel(
            qubit={},
            coupling={"0-1": {"cr_amp": ParameterModel(value=0.5)}},
        )
        state.merge_calib_data(calib_data)

        result = state.get_coupling_parameter("0-1", "cr_amp")
        assert result == 0.5

    def test_get_coupling_parameter_not_found(self):
        """Test getting a non-existent coupling parameter."""
        state = ExecutionState(execution_id="exec-001")

        result = state.get_coupling_parameter("0-1", "cr_amp")
        assert result is None


# Note: TestElapsedTimeCalculation tests were removed as elapsed time calculation
# was moved to datetime_utils.calculate_elapsed_time()
