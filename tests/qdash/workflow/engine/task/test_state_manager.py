"""Tests for TaskStateManager."""

import pytest

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import ParameterModel
from qdash.workflow.engine.task.state_manager import TaskStateManager


class TestTaskStateManagerInit:
    """Test TaskStateManager initialization."""

    def test_init_creates_containers_for_qids(self):
        """Test initialization creates containers for given qids."""
        qids = ["0", "1", "2"]
        tsm = TaskStateManager(qids=qids)

        for qid in qids:
            assert qid in tsm.task_result.qubit_tasks
            assert qid in tsm.task_result.coupling_tasks
            assert qid in tsm.calib_data.qubit
            assert tsm.task_result.qubit_tasks[qid] == []

    def test_init_without_qids(self):
        """Test initialization without qids creates empty containers."""
        tsm = TaskStateManager()

        assert tsm.task_result.qubit_tasks == {}
        assert tsm.task_result.global_tasks == []


class TestTaskCreation:
    """Test task creation and lookup."""

    def test_ensure_task_exists_creates_qubit_task(self):
        """Test _ensure_task_exists creates a qubit task."""
        tsm = TaskStateManager(qids=["0"])

        task = tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        assert task.name == "CheckRabi"
        assert task.status == TaskStatusModel.SCHEDULED
        assert len(tsm.task_result.qubit_tasks["0"]) == 1

    def test_ensure_task_exists_is_idempotent(self):
        """Test _ensure_task_exists returns existing task."""
        tsm = TaskStateManager(qids=["0"])

        task1 = tsm._ensure_task_exists("CheckRabi", "qubit", "0")
        task2 = tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        assert task1 is task2
        assert len(tsm.task_result.qubit_tasks["0"]) == 1

    def test_ensure_task_exists_creates_global_task(self):
        """Test _ensure_task_exists creates a global task."""
        tsm = TaskStateManager()

        task = tsm._ensure_task_exists("GlobalInit", "global", "")

        assert task.name == "GlobalInit"
        assert len(tsm.task_result.global_tasks) == 1

    def test_ensure_task_exists_creates_system_task(self):
        """Test _ensure_task_exists creates a system task."""
        tsm = TaskStateManager()

        task = tsm._ensure_task_exists("SystemCheck", "system", "")

        assert task.name == "SystemCheck"
        assert len(tsm.task_result.system_tasks) == 1

    def test_get_task_returns_task(self):
        """Test get_task returns the task."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")

        assert task.name == "CheckRabi"

    def test_get_task_raises_for_nonexistent(self):
        """Test get_task raises ValueError for nonexistent task."""
        tsm = TaskStateManager(qids=["0"])

        with pytest.raises(ValueError, match="not found"):
            tsm.get_task("Unknown", "qubit", "0")


class TestTaskStatusTransitions:
    """Test task status transitions."""

    def test_start_task_sets_running(self):
        """Test start_task sets status to RUNNING."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        tsm.start_task("CheckRabi", "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.status == TaskStatusModel.RUNNING
        assert task.start_at != ""

    def test_start_task_clears_warnings_of_an_earlier_attempt(self):
        """A new attempt starts without the warnings of the previous one."""
        from qdash.plugin_sdk import TaskWarning

        tsm = TaskStateManager(qids=["0"])
        task = tsm._ensure_task_exists("CheckRabi", "qubit", "0")
        task.warnings = [TaskWarning(code="weak_contrast", message="contrast 0.1")]

        tsm.start_task("CheckRabi", "qubit", "0")

        assert tsm.get_task("CheckRabi", "qubit", "0").warnings == []

    def test_retry_gets_a_fresh_task_id_and_keeps_calib_data(self):
        """A retry is a new result; the earlier attempt's published value stays in calib_data."""
        tsm = TaskStateManager(qids=["0"])
        first = ParameterModel(value=5.0)
        tsm.start_task("CheckFrequency", "qubit", "0")
        tsm.put_output_parameters("CheckFrequency", {"qubit_frequency": first}, "qubit", "0")
        tsm.update_task_status_to_failed("CheckFrequency", "boom", "qubit", "0", "trace")
        tsm.end_task("CheckFrequency", "qubit", "0")
        first_id = tsm.get_task("CheckFrequency", "qubit", "0").task_id

        tsm.start_task("CheckFrequency", "qubit", "0")

        task = tsm.get_task("CheckFrequency", "qubit", "0")
        assert task.task_id != first_id
        assert task.status == TaskStatusModel.RUNNING
        assert (task.end_at, task.elapsed_time, task.message, task.stack_trace) == (
            None,
            None,
            "",
            "",
        )
        assert task.output_parameters == {}
        assert task.output_parameter_names == []
        assert tsm.get_published_parameter_names("CheckFrequency", "qubit", "0") == set()
        assert tsm.calib_data.qubit["0"]["qubit_frequency"] is first

    def test_first_start_keeps_the_scheduled_task_id(self):
        tsm = TaskStateManager(qids=["0"])
        scheduled_id = tsm._ensure_task_exists("CheckRabi", "qubit", "0").task_id

        tsm.start_task("CheckRabi", "qubit", "0")

        assert tsm.get_task("CheckRabi", "qubit", "0").task_id == scheduled_id

    def test_end_task_sets_end_time(self):
        """Test end_task sets end_at and elapsed_time."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")
        tsm.start_task("CheckRabi", "qubit", "0")

        tsm.end_task("CheckRabi", "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.end_at != ""
        assert task.elapsed_time != ""

    def test_update_status_to_completed(self):
        """Test update_task_status_to_completed."""
        tsm = TaskStateManager(qids=["0"])

        tsm.update_task_status_to_completed("CheckRabi", "Done", "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.status == TaskStatusModel.COMPLETED
        assert task.message == "Done"

    def test_update_status_to_failed(self):
        """Test update_task_status_to_failed."""
        tsm = TaskStateManager(qids=["0"])

        tsm.update_task_status_to_failed("CheckRabi", "Error", "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.status == TaskStatusModel.FAILED
        assert task.message == "Error"


class TestParameterManagement:
    """Test parameter management."""

    def test_put_input_parameters(self):
        """Test put_input_parameters stores input params."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        tsm.put_input_parameters("CheckRabi", {"freq": 5.0}, "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.input_parameters == {"freq": 5.0}

    def test_put_run_parameters(self):
        """Test put_run_parameters stores run params on the task."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        run_params = {
            "shots": {
                "value": 1024,
                "value_type": "int",
                "unit": "",
                "description": "Number of shots",
            },
            "interval": {
                "value": 150,
                "value_type": "int",
                "unit": "us",
                "description": "Rep interval",
            },
        }
        tsm.put_run_parameters("CheckRabi", run_params, "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.run_parameters == run_params
        assert task.run_parameters["shots"]["value"] == 1024
        assert task.run_parameters["interval"]["unit"] == "us"

    def test_put_run_parameters_creates_task_if_missing(self):
        """Test put_run_parameters creates task if it doesn't exist."""
        tsm = TaskStateManager(qids=["0"])

        tsm.put_run_parameters("NewTask", {"shots": {"value": 512}}, "qubit", "0")

        task = tsm.get_task("NewTask", "qubit", "0")
        assert task.run_parameters == {"shots": {"value": 512}}

    def test_put_output_parameters_updates_task_and_calib_data(self):
        """Test put_output_parameters updates task and calibration data."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        output_param = ParameterModel(value=5.123, unit="GHz")
        tsm.put_output_parameters("CheckRabi", {"qubit_frequency": output_param}, "qubit", "0")

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert "qubit_frequency" in task.output_parameters
        assert "qubit_frequency" in tsm.calib_data.qubit["0"]

    def test_put_output_parameters_keys_calib_data_by_publish_targets(self):
        """calib_data mirrors the published database names, not the raw output name."""
        tsm = TaskStateManager(qids=["0"])
        output_param = ParameterModel(value=4.2, unit="GHz")

        tsm.put_output_parameters(
            "CheckAdaptiveFHChevron",
            {"fh_frequency": output_param},
            "qubit",
            "0",
            publish_targets={"fh_frequency": ("fh_frequency", "control_frequency_fh")},
        )

        task = tsm.get_task("CheckAdaptiveFHChevron", "qubit", "0")
        assert list(task.output_parameters) == ["fh_frequency"]
        calib = tsm.calib_data.qubit["0"]
        assert set(calib) == {"fh_frequency", "control_frequency_fh"}
        assert calib["fh_frequency"] is output_param
        assert calib["control_frequency_fh"].value == 4.2
        assert calib["control_frequency_fh"].parameter_name == "control_frequency_fh"

    def test_clear_output_parameters_removes_publish_targets(self):
        """Rolling back a task removes every published name it added."""
        tsm = TaskStateManager(qids=["0"])
        tsm.calib_data.qubit["0"]["t1"] = ParameterModel(value=30.0)
        tsm.put_output_parameters(
            "CheckAdaptiveFHChevron",
            {"fh_frequency": ParameterModel(value=4.2)},
            "qubit",
            "0",
            publish_targets={"fh_frequency": ("fh_frequency", "control_frequency_fh")},
        )

        tsm.clear_output_parameters("CheckAdaptiveFHChevron", "qubit", "0")

        assert tsm.get_task("CheckAdaptiveFHChevron", "qubit", "0").output_parameters == {}
        assert set(tsm.calib_data.qubit["0"]) == {"t1"}

    def test_clear_output_parameters_restores_values_they_replaced(self):
        """A rolled-back rerun gives back the previous valid value instead of deleting it."""
        tsm = TaskStateManager(qids=["0"])
        prior = ParameterModel(value=4.9, task_id="task-old")
        tsm.calib_data.qubit["0"]["qubit_frequency"] = prior
        tsm.start_task("CheckFrequency", "qubit", "0")
        tsm.put_output_parameters(
            "CheckFrequency",
            {"qubit_frequency": ParameterModel(value=6.5)},
            "qubit",
            "0",
            publish_targets={"qubit_frequency": ("qubit_frequency", "control_frequency")},
        )

        tsm.clear_output_parameters("CheckFrequency", "qubit", "0")

        task = tsm.get_task("CheckFrequency", "qubit", "0")
        assert task.output_parameters == {}
        assert task.output_parameter_names == []
        assert tsm.calib_data.qubit["0"] == {"qubit_frequency": prior}
        assert tsm.get_published_parameter_names("CheckFrequency", "qubit", "0") == set()

    def test_clear_output_parameters_leaves_untouched_calib_data_alone(self):
        """A task whose outputs never reached calib_data removes nothing on rollback."""
        tsm = TaskStateManager(qids=["0"])
        prior = ParameterModel(value=4.9)
        tsm.calib_data.qubit["0"]["qubit_frequency"] = prior
        task = tsm.ensure_task_exists("CheckFrequency", "qubit", "0")
        task.output_parameters = {"qubit_frequency": ParameterModel(value=6.5)}

        tsm.clear_output_parameters("CheckFrequency", "qubit", "0")

        assert tsm.calib_data.qubit["0"] == {"qubit_frequency": prior}

    def test_new_attempt_rolls_back_to_the_last_committed_value(self):
        """After a completed attempt, a failed retry restores that attempt's value."""
        tsm = TaskStateManager(qids=["0"])
        first = ParameterModel(value=5.0)
        tsm.start_task("CheckFrequency", "qubit", "0")
        tsm.put_output_parameters("CheckFrequency", {"qubit_frequency": first}, "qubit", "0")
        tsm.start_task("CheckFrequency", "qubit", "0")
        tsm.put_output_parameters(
            "CheckFrequency", {"qubit_frequency": ParameterModel(value=6.5)}, "qubit", "0"
        )

        tsm.clear_output_parameters("CheckFrequency", "qubit", "0")

        assert tsm.calib_data.qubit["0"]["qubit_frequency"] is first

    def test_repeated_put_in_one_attempt_keeps_the_original_snapshot(self):
        """Replacing outputs within an attempt drops names the first put published."""
        tsm = TaskStateManager(qids=["0"])
        prior = ParameterModel(value=4.9)
        tsm.calib_data.qubit["0"]["qubit_frequency"] = prior
        tsm.put_output_parameters(
            "CheckFrequency", {"control_frequency": ParameterModel(value=5.0)}, "qubit", "0"
        )
        tsm.put_output_parameters(
            "CheckFrequency", {"qubit_frequency": ParameterModel(value=6.5)}, "qubit", "0"
        )

        assert set(tsm.calib_data.qubit["0"]) == {"qubit_frequency"}
        assert tsm.get_task("CheckFrequency", "qubit", "0").output_parameter_names == [
            "qubit_frequency"
        ]
        tsm.clear_output_parameters("CheckFrequency", "qubit", "0")
        assert tsm.calib_data.qubit["0"] == {"qubit_frequency": prior}

    def test_rollback_keeps_a_value_another_task_wrote_since(self):
        tsm = TaskStateManager(qids=["0"])
        tsm.put_output_parameters(
            "CheckA", {"qubit_frequency": ParameterModel(value=5.0)}, "qubit", "0"
        )
        later = ParameterModel(value=5.2)
        tsm.put_output_parameters("CheckB", {"qubit_frequency": later}, "qubit", "0")

        tsm.clear_output_parameters("CheckA", "qubit", "0")

        assert tsm.calib_data.qubit["0"]["qubit_frequency"] is later

    def test_staged_outputs_stay_out_of_calib_data(self):
        """``publish=False`` keeps outputs on the task result only."""
        tsm = TaskStateManager(qids=["0"])
        prior = ParameterModel(value=4.9)
        tsm.calib_data.qubit["0"]["qubit_frequency"] = prior

        tsm.put_output_parameters(
            "CheckFrequency",
            {"qubit_frequency": ParameterModel(value=6.5)},
            "qubit",
            "0",
            publish=False,
        )

        task = tsm.get_task("CheckFrequency", "qubit", "0")
        assert task.output_parameters["qubit_frequency"].value == 6.5
        assert tsm.calib_data.qubit["0"] == {"qubit_frequency": prior}
        assert tsm.get_published_parameter_names("CheckFrequency", "qubit", "0") == set()

    def test_coupling_rollback_restores_the_previous_value(self):
        tsm = TaskStateManager()
        prior = ParameterModel(value=0.04)
        tsm.calib_data.coupling["0-1"] = {"zx90_gate_fidelity": prior}
        tsm.put_output_parameters(
            "CheckZX90", {"zx90_gate_fidelity": ParameterModel(value=0.5)}, "coupling", "0-1"
        )

        tsm.clear_output_parameters("CheckZX90", "coupling", "0-1")

        assert tsm.calib_data.coupling["0-1"] == {"zx90_gate_fidelity": prior}

    def test_duplicate_publish_targets_leave_task_and_calibration_state_unchanged(self):
        """Reject an ambiguous target before recording either output."""
        tsm = TaskStateManager(qids=["0"])
        tsm.calib_data.qubit["0"]["t1"] = ParameterModel(value=30.0)
        task = tsm.ensure_task_exists("CheckFrequency", "qubit", "0")

        with pytest.raises(ValueError, match="Multiple outputs publish to 'control_frequency'"):
            tsm.put_output_parameters(
                "CheckFrequency",
                {"first": ParameterModel(value=4.2), "second": ParameterModel(value=4.3)},
                "qubit",
                "0",
                publish_targets={
                    "first": ("control_frequency",),
                    "second": ("control_frequency",),
                },
            )

        assert task.output_parameters == {}
        assert set(tsm.calib_data.qubit["0"]) == {"t1"}
        assert tsm.get_published_parameter_names("CheckFrequency", "qubit", "0") == set()

    def test_put_output_parameters_for_coupling(self):
        """Test put_output_parameters for coupling task."""
        tsm = TaskStateManager()
        tsm.task_result.coupling_tasks["0-1"] = []
        tsm.calib_data.coupling["0-1"] = {}

        output_param = ParameterModel(value=0.05, unit="GHz")
        tsm.put_output_parameters(
            "CheckCoupling", {"coupling_strength": output_param}, "coupling", "0-1"
        )

        assert "coupling_strength" in tsm.calib_data.coupling["0-1"]

    def test_get_output_parameter_by_task_name(self):
        """Test get_output_parameter_by_task_name."""
        tsm = TaskStateManager(qids=["0"])
        output_param = ParameterModel(value=5.0)
        tsm.put_output_parameters("CheckRabi", {"freq": output_param}, "qubit", "0")

        result = tsm.get_output_parameter_by_task_name("CheckRabi", "qubit", "0")

        assert "freq" in result

    def test_clear_qubit_calib_data(self):
        """Test _clear_qubit_calib_data removes parameters."""
        tsm = TaskStateManager(qids=["0"])
        tsm.calib_data.qubit["0"] = {
            "qubit_frequency": ParameterModel(value=5.0),
            "t1": ParameterModel(value=100.0),
        }

        tsm._clear_qubit_calib_data("0", ["qubit_frequency"])

        assert "qubit_frequency" not in tsm.calib_data.qubit["0"]
        assert "t1" in tsm.calib_data.qubit["0"]


class TestCalibDataRetrieval:
    """Test calibration data retrieval."""

    def test_get_qubit_calib_data(self):
        """Test get_qubit_calib_data."""
        tsm = TaskStateManager(qids=["0"])
        tsm.calib_data.qubit["0"]["freq"] = ParameterModel(value=5.0)

        data = tsm.get_qubit_calib_data("0")

        assert "freq" in data

    def test_get_calib_data_returns_empty_for_unknown(self):
        """Test get_calib_data returns empty dict for unknown qid."""
        tsm = TaskStateManager()

        assert tsm.get_qubit_calib_data("unknown") == {}


class TestFigureAndDataPaths:
    """Test figure and data path management."""

    def test_set_figure_paths(self):
        """Test set_figure_paths."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        tsm.set_figure_paths("CheckRabi", "qubit", "0", ["/path/to/fig.png"], ["/path/to/fig.json"])

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.figure_path == ["/path/to/fig.png"]
        assert task.json_figure_path == ["/path/to/fig.json"]

    def test_set_raw_data_paths(self):
        """Test set_raw_data_paths."""
        tsm = TaskStateManager(qids=["0"])
        tsm._ensure_task_exists("CheckRabi", "qubit", "0")

        tsm.set_raw_data_paths("CheckRabi", "qubit", "0", ["/path/to/raw.csv"])

        task = tsm.get_task("CheckRabi", "qubit", "0")
        assert task.raw_data_path == ["/path/to/raw.csv"]
