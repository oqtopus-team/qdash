from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, patch

import pytest

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import OutputParameterSpec, ParameterModel, ParamsUpdater, TaskWarning
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.workflow.execution.task.results.publication import resolve_publish_targets
from qdash.workflow.execution.task.results.result_saver import (
    BACKEND_PARAMS_EXPORT_FAILED,
    ResultSaver,
)
from qdash_qubex_emulator.backend import QubexEmulatorBackend

if TYPE_CHECKING:
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.types import TaskProtocol


def _mock_backend() -> MagicMock:
    """A mock backend that serves as each of its own capabilities.

    ``backend.update_note`` and ``backend.create_params_updater`` then record what the saver
    asks the backend's capabilities for.
    """
    backend = MagicMock()
    backend.get_capability.side_effect = lambda _capability_type: backend
    return backend


def _store(
    qid: str = "1", data: dict[str, Any] | None = None, *, target_type: str = "qubit"
) -> InMemoryCalibrationStateStore:
    """A calibration state store holding one target of ``chip-1`` in ``proj-1``."""
    store = InMemoryCalibrationStateStore()
    store.seed(_target(qid, target_type), data or {})
    return store


def _target(qid: str = "1", target_type: str = "qubit") -> CalibrationTarget:
    return CalibrationTarget(
        project_id="proj-1",
        chip_id="chip-1",
        qid=qid,
        target_type="coupling" if target_type == "coupling" else "qubit",
    )


def test_save_calibration_stages_outputs_when_persistence_is_disabled() -> None:
    output_parameters = {
        "drive_amplitude": ParameterModel(value=0.12, unit="a.u."),
    }
    state = MagicMock()
    task_model = SimpleNamespace(
        output_parameters=output_parameters, native_export=None, status=TaskStatusModel.RUNNING
    )
    state.get_task.return_value = task_model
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
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()

    store = _store()
    saver = ResultSaver(
        state=state,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
        update_calibration_parameters=False,
        calibration_state=store,
    )

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.save(task, execution_record, "1", backend)

    backend.update_note.assert_called_once()
    assert backend.update_note.call_args.kwargs["task"] is task
    assert store.read_parameters(_target()) == {}
    assert store.history == []
    updater.update.assert_not_called()
    assert task_model.output_parameters["drive_amplitude"]["value"] == 0.12
    assert task_model.output_parameters["drive_amplitude"]["database_updated"] is False


def test_save_calibration_records_previous_database_value_for_persisted_output() -> None:
    output_parameters = {
        "drive_amplitude": ParameterModel(value=0.12, unit="a.u."),
    }
    task_model = SimpleNamespace(
        output_parameters=output_parameters, native_export=None, status=TaskStatusModel.RUNNING
    )
    state = MagicMock()
    state.get_task.return_value = task_model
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

    store = _store(data={"drive_amplitude": {"value": 0.08, "unit": "a.u."}})
    saver = ResultSaver(
        state=state,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
        calibration_state=store,
    )

    with patch.object(backend, "create_params_updater", return_value=None):
        saver.save(task, execution_record, "1", backend)

    stored = store.read_parameters(_target())
    assert stored is not None
    assert stored["drive_amplitude"]["value"] == 0.12
    record = store.record(_target())
    assert record is not None
    assert record.username == "alice"
    assert [entry.data for entry in store.history] == [stored]
    assert task_model.output_parameters["drive_amplitude"]["value"] == 0.12
    assert task_model.output_parameters["drive_amplitude"]["previous_database_value"] == 0.08
    assert task_model.output_parameters["drive_amplitude"]["database_updated"] is True


def test_save_calibration_records_previous_database_value_for_coupling() -> None:
    output_parameters = {"coupling_strength": ParameterModel(value=0.03, unit="GHz")}
    task_model = SimpleNamespace(
        output_parameters=output_parameters, native_export=None, status=TaskStatusModel.RUNNING
    )
    state = MagicMock()
    state.get_task.return_value = task_model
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
    store = _store(
        "0-1", {"coupling_strength": {"value": 0.02, "unit": "GHz"}}, target_type="coupling"
    )
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1", calibration_state=store)

    saver.save(task, execution_record, "0-1", backend)

    assert task_model.output_parameters["coupling_strength"]["previous_database_value"] == 0.02
    stored = store.read_parameters(_target("0-1", "coupling"))
    assert stored is not None
    assert stored["coupling_strength"]["value"] == 0.03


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
        output_parameters=output_parameters, native_export=None, status=TaskStatusModel.RUNNING
    )
    state = MagicMock()
    state.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    backend.name = "qubex"
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()
    store = _store(data={"qubit_frequency": {"value": 5.1}, "control_frequency": {"value": 5.0}})
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1", calibration_state=store)

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.save(
            cast("TaskProtocol", FrequencyTask()),
            execution_record,
            "1",
            backend,
        )

    updater.update.assert_called_once()
    qid, persisted = updater.update.call_args.args
    assert qid == "1"
    assert set(persisted) == {"qubit_frequency", "control_frequency"}
    assert persisted["qubit_frequency"]["value"] == 5.2
    assert persisted["control_frequency"]["value"] == 5.2
    assert store.read_parameters(_target()) == persisted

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
    state = MagicMock()
    task_model = SimpleNamespace(
        output_parameters=output_parameters, native_export=None, status=TaskStatusModel.RUNNING
    )
    state.get_task.return_value = task_model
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
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()

    store = _store()
    saver = ResultSaver(
        state=state,
        username="alice",
        calib_dir="/tmp/calib",
        task_manager_id="tm-1",
        calibration_state=store,
    )

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.save(task, execution_record, "1", backend)

    stored = store.read_parameters(_target())
    assert stored is not None
    assert stored["qubit_frequency"]["value"] == 7.15
    updater.update.assert_called_once()


def test_save_skips_tasks_the_backend_does_not_accept() -> None:
    backend = _mock_backend()
    backend.accepts_task.return_value = False
    task = MagicMock()
    store = _store()
    saver = ResultSaver(MagicMock(), "alice", "/tmp/calib", "tm-1", calibration_state=store)

    saver.save(task, cast("ExecutionRecord", SimpleNamespace()), "1", backend)

    backend.accepts_task.assert_called_once_with(task)
    assert store.read_parameters(_target()) == {}
    backend.update_note.assert_not_called()
    backend.create_params_updater.assert_not_called()


def _qubit_task_with_outputs(spec: dict[str, OutputParameterSpec]) -> "TaskProtocol":
    class QubitTask:
        backend = "qubex"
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
        ResultSaver._build_persistence_plan(task, outputs)


def test_rejected_note_never_writes_database_or_backend_params() -> None:
    output_parameters = {"drive_amplitude": ParameterModel(value=0.12, unit="a.u.")}
    task_model = SimpleNamespace(
        name="CheckRabi",
        task_id="task-1",
        output_parameters=output_parameters,
        native_export=None,
        status=TaskStatusModel.RUNNING,
    )
    state = MagicMock()
    state.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()
    store = _store()
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1", calibration_state=store)
    task = _qubit_task_with_outputs({})

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.record_rejected_note(task, execution_record, "1", backend)

    assert store.read_parameters(_target()) == {}
    # The rejected attempt still reaches the backend's calibration note, with its task.
    backend.update_note.assert_called_once()
    assert backend.update_note.call_args.kwargs["task"] is task
    updater.update.assert_not_called()
    assert task_model.output_parameters is output_parameters
    assert "database_updated" not in output_parameters["drive_amplitude"].model_dump()


def test_failed_task_outputs_never_reach_the_database_or_backend_params() -> None:
    output_parameters = {"qubit_frequency": ParameterModel(value=6.5, unit="GHz")}
    task_model = SimpleNamespace(
        name="CheckQubitFrequency",
        task_id="task-1",
        output_parameters=output_parameters,
        native_export=None,
        status=TaskStatusModel.FAILED,
    )
    state = MagicMock()
    state.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    backend = _mock_backend()
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()
    store = _store()
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1", calibration_state=store)
    task = _qubit_task_with_outputs({})

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.save(task, execution_record, "1", backend)

    assert store.read_parameters(_target()) == {}
    updater.update.assert_not_called()
    assert task_model.output_parameters is output_parameters


def test_backend_params_export_failure_becomes_a_task_warning() -> None:
    output_parameters = {"qubit_frequency": ParameterModel(value=5.2, unit="GHz")}
    earlier = TaskWarning(code="low_quality_level", message="weak peak")
    task_model = SimpleNamespace(
        output_parameters=output_parameters,
        native_export=None,
        status=TaskStatusModel.RUNNING,
        warnings=[earlier],
    )
    state = MagicMock()
    state.get_task.return_value = task_model
    execution_record = cast(
        "ExecutionRecord",
        SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="proj-1"),
    )
    task = MagicMock()
    task.get_name.return_value = "CheckQubitFrequency"
    task.get_task_type.return_value = "qubit"
    task.is_qubit_task.return_value = True
    task.is_coupling_task.return_value = False
    task.__class__.output_spec = {}
    backend = _mock_backend()
    backend.name = "qubex"
    updater = MagicMock(spec=ParamsUpdater)
    updater.update.return_value = set()
    updater.update.side_effect = OSError("params repository is read-only")
    store = _store()
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1", calibration_state=store)

    with patch.object(backend, "create_params_updater", return_value=updater):
        saver.save(task, execution_record, "1", backend)

    # The database write stands: the export runs after it and is not rolled back.
    stored = store.read_parameters(_target())
    assert stored is not None
    assert stored["qubit_frequency"]["value"] == 5.2
    assert task_model.output_parameters["qubit_frequency"]["database_updated"] is True
    [kept, warning] = task_model.warnings
    assert kept == earlier
    assert warning.code == BACKEND_PARAMS_EXPORT_FAILED
    assert warning.message == (
        "Outputs of CheckQubitFrequency were saved to the calibration database but not "
        "exported to the qubex parameter files (OSError: params repository is read-only)"
    )


def test_rejected_note_skips_a_task_the_backend_does_not_accept() -> None:
    backend = _mock_backend()
    backend.accepts_task.return_value = False
    state = MagicMock()
    saver = ResultSaver(state, "alice", "/tmp/calib", "tm-1")
    task = _qubit_task_with_outputs({})

    saver.record_rejected_note(
        task,
        cast("ExecutionRecord", SimpleNamespace(execution_id="e", chip_id="c", project_id="p")),
        "1",
        backend,
    )

    backend.update_note.assert_not_called()
    state.get_task.assert_not_called()
