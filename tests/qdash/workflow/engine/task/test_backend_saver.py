from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, cast
from unittest.mock import MagicMock, patch

import pytest

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import OutputParameterSpec, ParameterModel
from qdash.workflow.engine.task.backend_saver import BackendSaver, resolve_publish_targets
from qdash_qubex_emulator.backend import QubexEmulatorBackend

if TYPE_CHECKING:
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.types import TaskProtocol


def _mock_backend() -> MagicMock:
    """A mock backend that serves as each of its own capabilities.

    ``backend.update_note`` and ``backend.create_params_updater`` then record what the saver
    asks the backend's capabilities for.
    """
    backend = MagicMock()
    backend.get_capability.side_effect = lambda _capability_type: backend
    return backend


def test_save_mux_qid_syncs_backend_params_for_distributed_outputs() -> None:
    output_parameters = {
        "readout_frequency": ParameterModel(value=6.123, unit="GHz"),
        "readout_amplitude": ParameterModel(value=0.017, unit="a.u."),
    }
    state_manager = MagicMock()
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(
            chip_id="chip-1",
            project_id="proj-1",
        ),
    )
    task = MagicMock()
    task.get_name.return_value = "CheckResonatorSpectroscopy"
    task.get_task_type.return_value = "qubit"
    backend = _mock_backend()
    updater = MagicMock()

    saver = BackendSaver(
        state_manager=state_manager,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
    )

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as repo_cls,
        patch.object(backend, "create_params_updater", return_value=updater),
    ):
        repo_cls.return_value.get_calibration_data_for_update.return_value = {
            "readout_frequency": {"value": 5.987, "unit": "GHz"}
        }
        saver.save_mux_qid(task, execution_record, "1", backend)

    repo_cls.return_value.update_calib_data.assert_called_once_with(
        username="alice",
        qid="1",
        chip_id="chip-1",
        output_parameters=output_parameters,
        project_id="proj-1",
    )
    updater.update.assert_called_once_with("1", output_parameters)
    assert task_model.output_parameters["readout_frequency"]["value"] == 6.123
    assert task_model.output_parameters["readout_frequency"]["previous_database_value"] == 5.987
    assert task_model.output_parameters["readout_amplitude"]["previous_database_value"] is None
    assert task_model.output_parameters["readout_amplitude"]["database_updated"] is True


def test_save_calibration_stages_outputs_when_persistence_is_disabled() -> None:
    output_parameters = {
        "drive_amplitude": ParameterModel(value=0.12, unit="a.u."),
    }
    state_manager = MagicMock()
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(
            execution_id="exec-1",
            chip_id="chip-1",
            project_id="proj-1",
        ),
    )
    task = MagicMock()
    task.backend = "qubex"
    task.get_name.return_value = "CheckQubitSpectroscopy"
    task.get_task_type.return_value = "qubit"
    task.is_qubit_task.return_value = True
    task.is_coupling_task.return_value = False
    backend = _mock_backend()
    backend.name = "qubex"
    updater = MagicMock()

    saver = BackendSaver(
        state_manager=state_manager,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
        update_calibration_parameters=False,
    )

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch("qdash.repository.MongoCouplingCalibrationRepository") as coupling_repo_cls,
        patch.object(
            backend,
            "create_params_updater",
            return_value=updater,
        ),
    ):
        saver.save(task, execution_record, "1", backend, success=True)

    backend.update_note.assert_called_once()
    qubit_repo_cls.return_value.update_calib_data.assert_not_called()
    coupling_repo_cls.return_value.update_calib_data.assert_not_called()
    updater.update.assert_not_called()
    assert task_model.output_parameters["drive_amplitude"]["value"] == 0.12
    assert task_model.output_parameters["drive_amplitude"]["database_updated"] is False


def test_save_mux_qid_marks_outputs_when_persistence_is_disabled() -> None:
    output_parameters = {
        "readout_frequency": ParameterModel(value=6.123, unit="GHz"),
    }
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(chip_id="chip-1", project_id="proj-1"),
    )
    task = MagicMock()
    task.get_name.return_value = "CheckResonatorSpectroscopy"
    task.get_task_type.return_value = "qubit"
    backend = _mock_backend()

    saver = BackendSaver(
        state_manager=state_manager,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
        update_calibration_parameters=False,
    )

    with patch("qdash.repository.MongoQubitCalibrationRepository") as repo_cls:
        saver.save_mux_qid(task, execution_record, "1", backend)

    repo_cls.return_value.update_calib_data.assert_not_called()
    backend.update.assert_not_called()
    assert task_model.output_parameters["readout_frequency"]["value"] == 6.123
    assert task_model.output_parameters["readout_frequency"]["database_updated"] is False


def test_save_calibration_records_previous_database_value_for_persisted_output() -> None:
    output_parameters = {
        "drive_amplitude": ParameterModel(value=0.12, unit="a.u."),
    }
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(
            execution_id="exec-1",
            chip_id="chip-1",
            project_id="proj-1",
        ),
    )
    task = MagicMock()
    task.backend = "qubex"
    task.get_name.return_value = "CheckQubitSpectroscopy"
    task.get_task_type.return_value = "qubit"
    task.is_qubit_task.return_value = True
    task.is_coupling_task.return_value = False
    backend = _mock_backend()
    backend.name = "qubex"

    saver = BackendSaver(
        state_manager=state_manager,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
    )

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch("qdash.repository.MongoCouplingCalibrationRepository"),
        patch.object(backend, "create_params_updater", return_value=None),
    ):
        qubit_repo_cls.return_value.get_calibration_data_for_update.return_value = {
            "drive_amplitude": {"value": 0.08, "unit": "a.u."}
        }
        saver.save(task, execution_record, "1", backend, success=True)

    qubit_repo_cls.return_value.update_calib_data.assert_called_once_with(
        username="alice",
        qid="1",
        chip_id="chip-1",
        output_parameters=output_parameters,
        project_id="proj-1",
    )
    assert task_model.output_parameters["drive_amplitude"]["value"] == 0.12
    assert task_model.output_parameters["drive_amplitude"]["previous_database_value"] == 0.08
    assert task_model.output_parameters["drive_amplitude"]["database_updated"] is True


def test_save_calibration_records_previous_database_value_for_coupling() -> None:
    output_parameters = {"coupling_strength": ParameterModel(value=0.03, unit="GHz")}
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    task = MagicMock()
    task.backend = "qubex"
    task.get_name.return_value = "CheckCoupling"
    task.get_task_type.return_value = "coupling"
    task.is_qubit_task.return_value = False
    task.is_coupling_task.return_value = True
    backend = _mock_backend()
    backend.name = "qubex"
    saver = BackendSaver(state_manager, "alice", "/tmp/calib", "tm-1")

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository"),
        patch("qdash.repository.MongoCouplingCalibrationRepository") as coupling_repo_cls,
    ):
        coupling_repo_cls.return_value.get_calibration_data_for_update.return_value = {
            "coupling_strength": {"value": 0.02, "unit": "GHz"}
        }
        saver.save(task, execution_record, "0-1", backend, success=True)

    assert task_model.output_parameters["coupling_strength"]["previous_database_value"] == 0.02
    coupling_repo_cls.return_value.get_calibration_data_for_update.assert_called_once_with(
        username="alice", project_id="proj-1", chip_id="chip-1", qid="0-1"
    )


def test_resolve_publish_targets_defaults_to_output_name() -> None:
    class FrequencyTask:
        output_spec: ClassVar = {
            "fh_frequency": OutputParameterSpec(
                unit="GHz", publish_targets=("fh_frequency", "control_frequency_fh")
            ),
            "r2": OutputParameterSpec(),
        }

    targets = resolve_publish_targets(
        cast("TaskProtocol", FrequencyTask()),
        {"fh_frequency": ParameterModel(value=4.2), "r2": ParameterModel(value=0.9)},
    )

    assert targets == {
        "fh_frequency": ("fh_frequency", "control_frequency_fh"),
        "r2": ("r2",),
    }


def test_save_calibration_publishes_measurement_and_operational_frequency() -> None:
    class FrequencyTask:
        backend = "qubex"
        persist_calibration_note = True
        output_spec: ClassVar = {
            "qubit_frequency": OutputParameterSpec(
                unit="GHz",
                publish_targets=(
                    "qubit_frequency",
                    "control_frequency",
                ),
            )
        }

        @staticmethod
        def get_name() -> str:
            return "CheckChevron"

        @staticmethod
        def get_task_type() -> str:
            return "qubit"

        @staticmethod
        def is_qubit_task() -> bool:
            return True

        @staticmethod
        def is_coupling_task() -> bool:
            return False

    output_parameters = {
        "qubit_frequency": ParameterModel(value=5.2, unit="GHz"),
    }
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    backend.name = "qubex"
    updater = MagicMock()
    saver = BackendSaver(state_manager, "alice", "/tmp/calib", "tm-1")

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch("qdash.repository.MongoCouplingCalibrationRepository"),
        patch.object(
            backend,
            "create_params_updater",
            return_value=updater,
        ),
    ):
        qubit_repo_cls.return_value.get_calibration_data_for_update.return_value = {
            "qubit_frequency": {"value": 5.1},
            "control_frequency": {"value": 5.0},
        }
        saver.save(
            cast("TaskProtocol", FrequencyTask()),
            execution_record,
            "1",
            backend,
            success=True,
        )

    persisted = qubit_repo_cls.return_value.update_calib_data.call_args.kwargs["output_parameters"]
    assert set(persisted) == {"qubit_frequency", "control_frequency"}
    assert persisted["qubit_frequency"]["value"] == 5.2
    assert persisted["control_frequency"]["value"] == 5.2
    updater.update.assert_called_once_with("1", persisted)

    updates = task_model.output_parameters["qubit_frequency"]["database_updates"]
    assert updates == [
        {
            "parameter_name": "qubit_frequency",
            "previous_value": 5.1,
            "updated_value": 5.2,
            "updated": True,
        },
        {
            "parameter_name": "control_frequency",
            "previous_value": 5.0,
            "updated_value": 5.2,
            "updated": True,
        },
    ]


def test_save_persists_fake_task_outputs_like_qubex() -> None:
    """A Qubex emulator task's outputs reach the calibration database, so the qubex tasks
    that run after it on the Qubex emulator backend can resolve their inputs."""
    output_parameters = {
        "qubit_frequency": ParameterModel(value=7.15, unit="GHz"),
    }
    state_manager = MagicMock()
    task_model = SimpleNamespace(
        output_parameters=output_parameters, status=TaskStatusModel.RUNNING
    )
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    task = MagicMock()
    task.backend = "qubex_emulator"
    task.get_name.return_value = "QubexEmulatorBringUp"
    task.get_task_type.return_value = "qubit"
    task.is_qubit_task.return_value = True
    task.is_coupling_task.return_value = False
    task.__class__.output_spec = {}
    backend = QubexEmulatorBackend({"chip_id": "chip-1"})
    updater = MagicMock()

    saver = BackendSaver(
        state_manager=state_manager,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
    )

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch("qdash.repository.MongoCouplingCalibrationRepository"),
        patch.object(
            backend,
            "create_params_updater",
            return_value=updater,
        ),
    ):
        qubit_repo_cls.return_value.get_qubit_data.return_value = {}
        saver.save(task, execution_record, "1", backend, success=True)

    qubit_repo_cls.return_value.update_calib_data.assert_called_once()
    persisted = qubit_repo_cls.return_value.update_calib_data.call_args.kwargs["output_parameters"]
    assert "qubit_frequency" in persisted
    updater.update.assert_called_once()


def test_save_skips_tasks_the_backend_does_not_accept() -> None:
    backend = _mock_backend()
    backend.accepts_task.return_value = False
    task = MagicMock()
    saver = BackendSaver(MagicMock(), "alice", "/tmp/calib", "tm-1")

    with patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls:
        saver.save(task, cast("ExecutionRecord", SimpleNamespace()), "1", backend, success=True)

    backend.accepts_task.assert_called_once_with(task)
    qubit_repo_cls.assert_not_called()
    backend.update_note.assert_not_called()
    backend.create_params_updater.assert_not_called()


def _qubit_task_with_outputs(spec: dict[str, OutputParameterSpec]) -> "TaskProtocol":
    class QubitTask:
        backend = "qubex"
        persist_calibration_note = False
        output_spec: ClassVar = spec

        @staticmethod
        def get_name() -> str:
            return "CheckRabi"

        @staticmethod
        def get_task_type() -> str:
            return "qubit"

        @staticmethod
        def is_qubit_task() -> bool:
            return True

        @staticmethod
        def is_coupling_task() -> bool:
            return False

    return cast("TaskProtocol", QubitTask())


def test_build_persistence_plan_rejects_two_outputs_publishing_one_name() -> None:
    task = _qubit_task_with_outputs(
        {
            "qubit_frequency": OutputParameterSpec(
                unit="GHz", publish_targets=("qubit_frequency", "control_frequency")
            ),
            "control_frequency": OutputParameterSpec(unit="GHz"),
        }
    )
    outputs = {
        "qubit_frequency": ParameterModel(value=5.2, unit="GHz"),
        "control_frequency": ParameterModel(value=5.0, unit="GHz"),
    }

    with pytest.raises(ValueError, match="Multiple outputs publish to 'control_frequency'"):
        BackendSaver._build_persistence_plan(task, outputs)


@pytest.mark.parametrize("force_update_params", [False, True])
def test_unsuccessful_save_never_writes_database_or_backend_params(
    force_update_params: bool,
) -> None:
    output_parameters = {"drive_amplitude": ParameterModel(value=0.12, unit="a.u.")}
    task_model = SimpleNamespace(
        name="CheckRabi",
        task_id="task-1",
        output_parameters=output_parameters,
        status=TaskStatusModel.RUNNING,
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    updater = MagicMock()
    saver = BackendSaver(
        state_manager, "alice", "/tmp/calib", "tm-1", force_update_params=force_update_params
    )

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch.object(backend, "create_params_updater", return_value=updater),
    ):
        qubit_repo_cls.return_value.get_calibration_data_for_update.return_value = {}
        saver.save(_qubit_task_with_outputs({}), execution_record, "1", backend, success=False)

    qubit_repo_cls.return_value.update_calib_data.assert_not_called()
    qubit_repo_cls.return_value.get_calibration_data_for_update.assert_not_called()
    backend.update_note.assert_not_called()
    updater.update.assert_not_called()
    assert task_model.output_parameters is output_parameters
    assert "database_updated" not in output_parameters["drive_amplitude"].model_dump()


@pytest.mark.parametrize("mux", [False, True])
def test_failed_task_outputs_never_reach_the_database_or_backend_params(mux: bool) -> None:
    output_parameters = {"qubit_frequency": ParameterModel(value=6.5, unit="GHz")}
    task_model = SimpleNamespace(
        name="CheckQubitFrequency",
        task_id="task-1",
        output_parameters=output_parameters,
        status=TaskStatusModel.FAILED,
    )
    state_manager = MagicMock()
    state_manager.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    updater = MagicMock()
    saver = BackendSaver(state_manager, "alice", "/tmp/calib", "tm-1", force_update_params=True)
    task = _qubit_task_with_outputs({})

    with (
        patch("qdash.repository.MongoQubitCalibrationRepository") as qubit_repo_cls,
        patch.object(backend, "create_params_updater", return_value=updater),
    ):
        if mux:
            saver.save_mux_qid(task, execution_record, "1", backend)
        else:
            saver.save(task, execution_record, "1", backend, success=True)

    qubit_repo_cls.return_value.update_calib_data.assert_not_called()
    updater.update.assert_not_called()
    assert task_model.output_parameters is output_parameters
