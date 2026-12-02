"""Tests for QubexTask._load_parameters_from_db."""

from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import MagicMock, call, patch

import pytest
from typing_extensions import override

from qdash.datamodel.task import InputParameterModel as ParameterModel
from qdash.datamodel.task import InputParameterSpec
from qdash.datamodel.task import ParameterModel as BaseParameterModel
from qdash.workflow.calibtasks.base import RunResult
from qdash.workflow.calibtasks.qubex.base import (
    EF_RABI_CONTEXT_PARAMETERS,
    RABI_CONTEXT_PARAMETERS,
    QubexTask,
    readout_duration_run_parameter,
)


class ConcreteQubexTask(QubexTask):
    """Concrete subclass of QubexTask for testing."""

    name: str = "TestTask"
    task_type: str = "qubit"

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result={})

    @override
    def postprocess(self, backend: Any, qid: str, result: RunResult) -> None:
        pass


class ReadoutDurationTask(ConcreteQubexTask):
    name: str = "ReadoutDurationTask"
    run_spec: ClassVar = {"readout_duration": readout_duration_run_parameter()}


def test_all_qubex_tasks_use_two_hour_timeout() -> None:
    unexpected_timeouts = {
        name: task_class.timeout
        for name, task_class in QubexTask.registry["qubex"].items()
        if task_class.timeout != 60 * 120
    }

    assert unexpected_timeouts == {}


@pytest.mark.parametrize(
    ("task_name", "role_prefixes"),
    [
        ("CreateHPIPulse", {"": "self"}),
        ("CreatePIPulse", {"": "self"}),
        ("CreateDRAGHPIPulse", {"": "self"}),
        ("CreateDRAGPIPulse", {"": "self"}),
        ("CheckHPIPulse", {"": "self"}),
        ("CheckPIPulse", {"": "self"}),
        ("CheckDRAGHPIPulse", {"": "self"}),
        ("CheckDRAGPIPulse", {"": "self"}),
        ("CheckT1", {"": "self"}),
        ("CheckT1Average", {"": "self"}),
        ("CheckT2Echo", {"": "self"}),
        ("CheckT2EchoAverage", {"": "self"}),
        ("CheckRamsey", {"": "self"}),
        ("RandomizedBenchmarking", {"": "self"}),
        ("X90InterleavedRandomizedBenchmarking", {"": "self"}),
        ("X180InterleavedRandomizedBenchmarking", {"": "self"}),
        ("CheckCrossResonance", {"control_": "control", "target_": "target"}),
        ("CreateZX90", {"control_": "control", "target_": "target"}),
        ("CheckZX90", {"control_": "control", "target_": "target"}),
        (
            "ZX90InterleavedRandomizedBenchmarking",
            {"control_": "control", "target_": "target"},
        ),
    ],
)
def test_rabi_dependent_tasks_declare_normalization_context(
    task_name: str, role_prefixes: dict[str, str]
) -> None:
    task_class = QubexTask.registry["qubex"][task_name]
    assert "readout_duration" in task_class.run_spec

    for prefix, role in role_prefixes.items():
        for parameter in RABI_CONTEXT_PARAMETERS:
            spec = task_class.input_spec[f"{prefix}{parameter.name}"]
            assert spec.parameter_name == parameter.name
            assert spec.qid_role == role
            assert spec.unit == parameter.unit
            assert spec.resolution == "database_required"


def test_readout_duration_resolves_to_effective_session_value() -> None:
    task = ReadoutDurationTask()
    backend = MagicMock()
    backend.get_instance.return_value.readout_duration = 1024.0

    task.resolve_run_parameters(backend, "0")

    assert task.run_parameters["readout_duration"].value == 1024.0


def test_readout_duration_rejects_value_that_differs_from_session() -> None:
    task = ReadoutDurationTask()
    task.run_parameters["readout_duration"].value = 2048.0
    backend = MagicMock()
    backend.get_instance.return_value.readout_duration = 1024.0

    with pytest.raises(ValueError, match="session-scoped"):
        task.resolve_run_parameters(backend, "0")


def test_restore_ef_context_uses_transition_label(monkeypatch: pytest.MonkeyPatch) -> None:
    task = ConcreteQubexTask()
    task.input_parameters = {
        name: ParameterModel(value=value, task_id="ef-rabi-task")
        for name, value in {
            "ef_rabi_amplitude": 0.4,
            "ef_rabi_frequency": 12.5,
            "ef_rabi_phase": 0.1,
            "ef_rabi_offset": 0.2,
            "ef_rabi_angle": 0.3,
            "ef_rabi_noise": 0.01,
            "ef_rabi_distance": -0.2,
            "ef_rabi_reference_phase": 0.4,
            "ef_rabi_r2": 0.98,
            "ef_hpi_amplitude": 0.16,
            "ef_hpi_duration": 32.0,
            "ef_pi_amplitude": 0.31,
            "ef_pi_duration": 32.0,
        }.items()
    }
    source_task = SimpleNamespace(
        run_parameters={"readout_duration": {"value": 1024.0}}, input_parameters={}
    )
    repository = MagicMock()
    repository.find.return_value = [source_task]
    monkeypatch.setattr(
        "qdash.workflow.calibtasks.qubex.base.MongoTaskResultHistoryRepository",
        MagicMock(return_value=repository),
    )
    exp = MagicMock()
    exp.readout_duration = 1024.0
    exp.get_qubit_label.return_value = "Q00"
    exp.ctx.resolve_ef_label.return_value = "Q00-ef"
    backend = MagicMock()
    backend.config = {"project_id": "project"}
    backend.get_instance.return_value = exp

    task.prepare_run(backend, "0")

    stored = exp.store_rabi_params.call_args.args[0]
    assert set(stored) == {"Q00-ef"}
    assert stored["Q00-ef"].frequency == pytest.approx(0.0125)
    exp.calib_note.update_hpi_param.assert_called_once()
    assert exp.calib_note.update_hpi_param.call_args.args[0] == "Q00-ef"
    exp.calib_note.update_pi_param.assert_called_once()
    assert exp.calib_note.update_pi_param.call_args.args[0] == "Q00-ef"


def test_ef_rabi_context_units_are_transition_specific() -> None:
    assert {parameter.name: parameter.unit for parameter in EF_RABI_CONTEXT_PARAMETERS} == {
        "ef_rabi_amplitude": "a.u.",
        "ef_rabi_frequency": "MHz",
        "ef_rabi_phase": "a.u.",
        "ef_rabi_offset": "a.u.",
        "ef_rabi_angle": "rad",
        "ef_rabi_noise": "a.u.",
        "ef_rabi_distance": "a.u.",
        "ef_rabi_reference_phase": "a.u.",
        "ef_rabi_r2": "",
    }


def test_restore_ef_rabi_context_points_to_ef_source_task_when_provenance_is_missing() -> None:
    task = ConcreteQubexTask()
    task.input_parameters = {
        name: ParameterModel(value=value)
        for name, value in {
            "ef_rabi_amplitude": 0.4,
            "ef_rabi_frequency": 12.5,
            "ef_rabi_phase": 0.1,
            "ef_rabi_offset": 0.2,
            "ef_rabi_angle": 0.3,
            "ef_rabi_noise": 0.01,
            "ef_rabi_distance": -0.2,
            "ef_rabi_reference_phase": 0.4,
            "ef_rabi_r2": 0.98,
        }.items()
    }

    with pytest.raises(ValueError, match="Run CheckEFRabi"):
        task._restore_ef_rabi_context(MagicMock(), "0")


def test_readout_duration_is_restored_for_legacy_snapshot() -> None:
    task = ReadoutDurationTask()
    task.run_parameters = {}
    backend = MagicMock()
    backend.get_instance.return_value.readout_duration = 1024.0

    task.resolve_run_parameters(backend, "0")

    assert task.run_parameters["readout_duration"].value == 1024.0


def _make_backend(project_id: str = "proj1", chip_id: str = "chip1") -> MagicMock:
    """Create a mock QubexBackend with config."""
    backend = MagicMock()
    backend.config = {"project_id": project_id, "chip_id": chip_id}
    return backend


class TestLoadParametersFromDbQubitTask:
    """Test _load_parameters_from_db for single-qubit tasks."""

    def test_qubit_task_uses_parameter_name_as_lookup_key(self):
        """When parameter_name is set, it should be used as the DB lookup key
        instead of the dict key."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "control_qubit_frequency": ParameterModel(
                parameter_name="qubit_frequency", qid_role="", unit="GHz"
            ),
        }

        qubit_data = {
            "qubit_frequency": {
                "value": 5.2,
                "unit": "GHz",
                "description": "Qubit freq",
                "execution_id": "execution-1",
                "task_id": "task-1",
            },
        }

        backend = _make_backend()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as MockQubitRepo:
            MockQubitRepo.return_value.get_calibration_data.return_value = qubit_data
            task._load_parameters_from_db(backend, "0")

        param = task.input_parameters["control_qubit_frequency"]
        assert param is not None
        assert param.value == 5.2
        assert param.execution_id == "execution-1"
        assert param.task_id == "task-1"

    def test_input_parameter_alias_resolves_legacy_database_key(self) -> None:
        class AliasedInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "pi_duration": InputParameterSpec.required_database(
                    parameter_aliases=("pi_length",),
                )
            }

        task = AliasedInputTask()
        task._populate_parameters(
            {
                "": [
                    {"pi_length": {"value": 32, "unit": "ns"}},
                    {"pi_duration": {"value": 48, "unit": "ns"}},
                ]
            }
        )

        assert task.input_parameters["pi_duration"].value == 32
        assert task.input_parameters["pi_duration"].unit == "ns"

        canonical_task = AliasedInputTask()
        canonical_task._populate_parameters(
            {
                "": [
                    {
                        "pi_duration": {"value": 48, "unit": "ns"},
                        "pi_length": {"value": 32, "unit": "ns"},
                    }
                ]
            }
        )

        assert canonical_task.input_parameters["pi_duration"].value == 48

    def test_input_parameter_fallback_uses_measurement_when_operational_value_is_missing(
        self,
    ) -> None:
        class FrequencyInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "control_frequency": InputParameterSpec.required_database(
                    fallback_parameter_names=("qubit_frequency",),
                )
            }

        fallback_task = FrequencyInputTask()
        fallback_task._populate_parameters(
            {"": [{"qubit_frequency": {"value": 5.2, "unit": "GHz"}}]}
        )

        fallback_parameter = fallback_task.input_parameters["control_frequency"]
        assert fallback_parameter.value == 5.2
        assert fallback_parameter.parameter_name == "qubit_frequency"

        canonical_task = FrequencyInputTask()
        canonical_task._populate_parameters(
            {
                "": [
                    {
                        "control_frequency": {"value": 5.1, "unit": "GHz"},
                        "qubit_frequency": {"value": 5.2, "unit": "GHz"},
                    }
                ]
            }
        )

        canonical_parameter = canonical_task.input_parameters["control_frequency"]
        assert canonical_parameter.value == 5.1
        assert canonical_parameter.parameter_name == "control_frequency"

    def test_input_parameter_prefers_operational_value_across_sources(self) -> None:
        class FrequencyInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "control_frequency": InputParameterSpec.required_database(
                    fallback_parameter_names=("qubit_frequency",),
                )
            }

        task = FrequencyInputTask()
        task._populate_parameters(
            {
                "": [
                    {"qubit_frequency": {"value": 5.2, "unit": "GHz"}},
                    {"control_frequency": {"value": 5.1, "unit": "GHz"}},
                ]
            }
        )

        parameter = task.input_parameters["control_frequency"]
        assert parameter.value == 5.1
        assert parameter.parameter_name == "control_frequency"

    def test_qubit_task_falls_back_to_dict_key_when_no_parameter_name(self):
        """When parameter_name is empty, dict key is used as lookup."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "qubit_frequency": ParameterModel(unit="GHz"),
        }

        qubit_data = {
            "qubit_frequency": {"value": 4.8, "unit": "GHz"},
        }

        backend = _make_backend()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as MockQubitRepo:
            MockQubitRepo.return_value.get_calibration_data.return_value = qubit_data
            task._load_parameters_from_db(backend, "0")

        param = task.input_parameters["qubit_frequency"]
        assert param is not None
        assert param.value == 4.8

    def test_explicit_required_resolution_fails_without_database_value(self):
        class RequiredInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "frequency": InputParameterSpec(
                    resolution="database_required",
                    user_override="allowed",
                    default=None,
                )
            }

        task = RequiredInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {}
            with pytest.raises(ValueError, match="Required input parameter 'frequency'"):
                task._load_parameters_from_db(_make_backend(), "0")

    def test_database_or_default_uses_explicit_default(self):
        class DefaultInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "amplitude": InputParameterSpec(
                    resolution="database_or_default",
                    user_override="allowed",
                    default=0.25,
                    unit="a.u.",
                )
            }

        task = DefaultInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {}
            task._load_parameters_from_db(_make_backend(), "0")

        assert task.input_parameters["amplitude"].value == 0.25

    def test_database_optional_remains_none_without_database_value(self):
        class OptionalInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "anharmonicity": InputParameterSpec.database_optional(unit="GHz")
            }

        task = OptionalInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {}
            task._load_parameters_from_db(_make_backend(), "0")

        parameter = task.input_parameters["anharmonicity"]
        assert parameter.value is None

    def test_database_optional_loads_database_value(self):
        class OptionalInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "anharmonicity": InputParameterSpec.database_optional(unit="GHz")
            }

        task = OptionalInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {
                "anharmonicity": {"value": -0.3, "unit": "GHz"}
            }
            task._load_parameters_from_db(_make_backend(), "0")

        parameter = task.input_parameters["anharmonicity"]
        assert parameter.value == -0.3
        assert parameter.unit == "GHz"

    def test_database_resolution_preserves_input_ui_group_metadata(self):
        class GroupedInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "reference": InputParameterSpec.required_database(
                    ui_group="Normalization",
                    ui_group_collapsed=True,
                )
            }

        task = GroupedInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {
                "reference": {"value": 0.25}
            }
            task._load_parameters_from_db(_make_backend(), "0")

        parameter = task.input_parameters["reference"]
        assert parameter.ui_group == "Normalization"
        assert parameter.ui_group_collapsed is True

    def test_default_only_ignores_database_value(self):
        class FixedInputTask(ConcreteQubexTask):
            input_spec: ClassVar[dict[str, InputParameterSpec]] = {
                "length": InputParameterSpec(
                    resolution="default_only",
                    user_override="forbidden",
                    default=100,
                    unit="ns",
                )
            }

        task = FixedInputTask()
        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            mock_repo.return_value.get_calibration_data.return_value = {"length": {"value": 200}}
            task._load_parameters_from_db(_make_backend(), "0")

        assert task.input_parameters["length"].value == 100

    def test_preprocess_does_not_reload_database_after_snapshot_resolution(self):
        task = ConcreteQubexTask()
        task.input_parameters = {"frequency": ParameterModel(value=5.1, unit="GHz")}
        task.input_parameters_from_snapshot = True

        with patch(
            "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
        ) as mock_repo:
            result = task.preprocess(_make_backend(), "0")

        mock_repo.assert_not_called()
        assert result.input_parameters["frequency"].value == 5.1


class TestLoadParametersFromDbCouplingTask:
    """Test _load_parameters_from_db for coupling tasks."""

    def test_control_qubit_param_loaded_from_qubit_document(self):
        """For qid_role='control', parameter should be loaded from control qubit's
        QubitDocument using parameter_name as the lookup key."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "control_qubit_frequency": ParameterModel(
                parameter_name="qubit_frequency", qid_role="control", unit="GHz"
            ),
        }

        control_qubit_data = {
            "qubit_frequency": {"value": 5.0, "unit": "GHz"},
        }
        target_qubit_data = {
            "qubit_frequency": {"value": 6.0, "unit": "GHz"},
        }
        coupling_data: dict[str, Any] = {}

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        param = task.input_parameters["control_qubit_frequency"]
        assert param is not None
        assert param.value == 5.0

    def test_target_qubit_param_loaded_from_qubit_document(self):
        """For qid_role='target', parameter should be loaded from target qubit's
        QubitDocument using parameter_name."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "target_qubit_frequency": ParameterModel(
                parameter_name="qubit_frequency", qid_role="target", unit="GHz"
            ),
        }

        control_qubit_data: dict[str, Any] = {}
        target_qubit_data = {
            "qubit_frequency": {"value": 6.5, "unit": "GHz"},
        }
        coupling_data: dict[str, Any] = {}

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        param = task.input_parameters["target_qubit_frequency"]
        assert param is not None
        assert param.value == 6.5

    def test_cr_amplitude_falls_back_to_coupling_document(self):
        """cr_amplitude has qid_role='control' but data lives in CouplingDocument.
        The fallback mechanism should find it there."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "cr_amplitude": ParameterModel(
                parameter_name="cr_amplitude", qid_role="control", unit="a.u."
            ),
        }

        # cr_amplitude is NOT in control qubit data
        control_qubit_data: dict[str, Any] = {}
        target_qubit_data: dict[str, Any] = {}
        # But IS in coupling data
        coupling_data = {
            "cr_amplitude": {"value": 0.45, "unit": "a.u."},
        }

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        param = task.input_parameters["cr_amplitude"]
        assert param is not None
        assert param.value == 0.45

    def test_coupling_role_param_loaded_from_coupling_document(self):
        """For qid_role='coupling', parameter should be loaded directly from
        CouplingDocument."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "zx_rotation_rate": ParameterModel(
                parameter_name="zx_rotation_rate", qid_role="coupling", unit="a.u."
            ),
        }

        control_qubit_data: dict[str, Any] = {}
        target_qubit_data: dict[str, Any] = {}
        coupling_data = {
            "zx_rotation_rate": {"value": 1.23, "unit": "a.u."},
        }

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        param = task.input_parameters["zx_rotation_rate"]
        assert param is not None
        assert param.value == 1.23

    def test_parameter_not_found_creates_empty_parameter_model(self):
        """Legacy None declarations retain their compatibility behavior."""
        task = ConcreteQubexTask()
        task.input_parameters = cast("Any", {"missing_param": None})

        control_qubit_data: dict[str, Any] = {}
        target_qubit_data: dict[str, Any] = {}
        coupling_data: dict[str, Any] = {}

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        result = task.input_parameters["missing_param"]
        assert isinstance(result, BaseParameterModel)
        assert "not found" in result.description

    def test_required_database_parameter_raises_when_missing(self):
        task = ConcreteQubexTask()
        task.input_parameters = {
            "missing_param": ParameterModel(source="database", required=True, value=None),
        }

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as mock_qubit_repo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as mock_coupling_repo,
        ):
            mock_qubit_repo.return_value.get_calibration_data.side_effect = [{}, {}]
            mock_coupling_repo.return_value.get_calibration_data.return_value = {}

            with pytest.raises(ValueError, match="Required input parameter 'missing_param'"):
                task._load_parameters_from_db(backend, "0-1")

    def test_mixed_parameters_from_multiple_sources(self):
        """A coupling task with parameters from all three sources should load
        each from the correct source."""
        task = ConcreteQubexTask()
        task.input_parameters = {
            "control_qubit_frequency": ParameterModel(
                parameter_name="qubit_frequency", qid_role="control", unit="GHz"
            ),
            "target_qubit_frequency": ParameterModel(
                parameter_name="qubit_frequency", qid_role="target", unit="GHz"
            ),
            "zx_rotation_rate": ParameterModel(
                parameter_name="zx_rotation_rate", qid_role="coupling", unit="a.u."
            ),
            "cr_amplitude": ParameterModel(
                parameter_name="cr_amplitude", qid_role="control", unit="a.u."
            ),
        }

        control_qubit_data = {"qubit_frequency": {"value": 5.0}}
        target_qubit_data = {"qubit_frequency": {"value": 6.0}}
        coupling_data = {
            "zx_rotation_rate": {"value": 1.5},
            "cr_amplitude": {"value": 0.3},
        }

        backend = _make_backend()
        with (
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoQubitCalibrationRepository"
            ) as MockQubitRepo,
            patch(
                "qdash.workflow.calibtasks.qubex.base.MongoCouplingCalibrationRepository"
            ) as MockCouplingRepo,
        ):
            qubit_repo = MockQubitRepo.return_value
            qubit_repo.get_calibration_data.side_effect = [
                control_qubit_data,
                target_qubit_data,
            ]
            MockCouplingRepo.return_value.get_calibration_data.return_value = coupling_data

            task._load_parameters_from_db(backend, "0-1")

        p1 = task.input_parameters["control_qubit_frequency"]
        assert p1 is not None
        assert p1.value == 5.0
        p2 = task.input_parameters["target_qubit_frequency"]
        assert p2 is not None
        assert p2.value == 6.0
        p3 = task.input_parameters["zx_rotation_rate"]
        assert p3 is not None
        assert p3.value == 1.5
        p4 = task.input_parameters["cr_amplitude"]
        assert p4 is not None
        assert p4.value == 0.3


class TestRestoreCalibrationContext:
    """Test synchronization from resolved task inputs to Qubex context."""

    def test_restores_hpi_pulse_from_resolved_inputs(self) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            "hpi_amplitude": ParameterModel(value=0.12),
            "hpi_duration": ParameterModel(value=32),
        }
        exp = MagicMock()
        exp.get_qubit_label.return_value = "Q00"
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_qubit_pulse_context(backend, "0")

        exp.calib_note.update_hpi_param.assert_called_once()
        label, pulse = exp.calib_note.update_hpi_param.call_args.args
        assert label == "Q00"
        assert pulse["amplitude"] == 0.12
        assert pulse["duration"] == 32

    @pytest.mark.parametrize(
        ("pulse_type", "duration"),
        [("pi", 40), ("drag_hpi", 20), ("drag_pi", 28)],
    )
    def test_restores_other_pulses_from_duration_inputs(
        self,
        pulse_type: str,
        duration: int,
    ) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            f"{pulse_type}_amplitude": ParameterModel(value=0.12),
            f"{pulse_type}_duration": ParameterModel(value=duration),
        }
        if pulse_type.startswith("drag_"):
            task.input_parameters[f"{pulse_type}_beta"] = ParameterModel(value=0.25)
        exp = MagicMock()
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_qubit_pulse_context(backend, "0")

        update = getattr(exp.calib_note, f"update_{pulse_type}_param")
        update.assert_called_once()
        _, pulse = update.call_args.args
        assert pulse["duration"] == duration
        if pulse_type.startswith("drag_"):
            assert pulse["beta"] == 0.25

    @pytest.mark.parametrize(
        ("amplitude", "duration", "beta"),
        [
            (0.0, 0.0, 0.0),
            (0.1, 0.0, -0.4),
            (0.0, 40.0, -0.4),
            (0.1, 40.0, float("inf")),
        ],
    )
    def test_skips_unusable_optional_drag_fallback_values(
        self,
        amplitude: float,
        duration: float,
        beta: float,
    ) -> None:
        """An absent optional DRAG calibration should not replace the Qubex context."""
        optional_drag_spec = {
            name: InputParameterSpec.database_or_default(default=0)
            for name in ("drag_pi_amplitude", "drag_pi_duration", "drag_pi_beta")
        }
        with patch.object(ConcreteQubexTask, "input_spec", optional_drag_spec):
            task = ConcreteQubexTask()
            task.input_parameters = {
                "drag_pi_amplitude": ParameterModel(value=amplitude),
                "drag_pi_duration": ParameterModel(value=duration),
                "drag_pi_beta": ParameterModel(value=beta),
            }
            exp = MagicMock()
            backend = MagicMock()
            backend.get_instance.return_value = exp

            task._restore_qubit_pulse_context(backend, "0")

        exp.calib_note.update_drag_pi_param.assert_not_called()

    def test_does_not_treat_required_drag_values_as_optional_fallbacks(self) -> None:
        """The optional sentinel policy should not alter existing required DRAG groups."""
        required_drag_spec = {
            name: InputParameterSpec.required_database()
            for name in ("drag_pi_amplitude", "drag_pi_duration", "drag_pi_beta")
        }
        with patch.object(ConcreteQubexTask, "input_spec", required_drag_spec):
            task = ConcreteQubexTask()
            task.input_parameters = {
                "drag_pi_amplitude": ParameterModel(value=0.0),
                "drag_pi_duration": ParameterModel(value=0.0),
                "drag_pi_beta": ParameterModel(value=0.0),
            }
            exp = MagicMock()
            backend = MagicMock()
            backend.get_instance.return_value = exp

            task._restore_qubit_pulse_context(backend, "0")

        exp.calib_note.update_drag_pi_param.assert_called_once()

    def test_restores_two_qubit_pulses_using_each_qubit_id(self) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            "control_hpi_amplitude": ParameterModel(value=0.12),
            "control_hpi_duration": ParameterModel(value=32),
            "target_hpi_amplitude": ParameterModel(value=0.13),
            "target_hpi_duration": ParameterModel(value=36),
        }
        exp = MagicMock()
        exp.get_qubit_label.side_effect = lambda qid: f"Q{qid:02d}"
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_qubit_pulse_context(backend, "72-73")

        assert exp.get_qubit_label.call_args_list == [call(72), call(73)]
        assert exp.calib_note.update_hpi_param.call_count == 2
        control_call, target_call = exp.calib_note.update_hpi_param.call_args_list
        assert control_call.args[0] == "Q72"
        assert control_call.args[1]["amplitude"] == 0.12
        assert target_call.args[0] == "Q73"
        assert target_call.args[1]["amplitude"] == 0.13

    def test_restores_cr_context_from_resolved_inputs(self) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            name: ParameterModel(value=value)
            for name, value in {
                "cr_duration": 192.0,
                "cr_amplitude": 0.2,
                "cr_phase": 0.1,
                "cr_beta": 0.25,
                "cancel_amplitude": 0.03,
                "cancel_phase": -0.2,
                "cancel_beta": 0.0,
                "rotary_amplitude": 0.04,
                "zx_rotation_rate": 0.005,
                "cr_ramptime": 16.0,
            }.items()
        }
        exp = MagicMock()
        exp.get_qubit_label.side_effect = lambda qid: f"Q0{qid}"
        exp.calib_note.get_cr_param.return_value = None
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_cr_context(backend, "0-1")

        exp.calib_note.update_cr_param.assert_called_once()
        label, cr_param = exp.calib_note.update_cr_param.call_args.args
        assert label == "Q00-Q01"
        assert cr_param["cr_amplitude"] == 0.2
        assert cr_param["duration"] == 192.0
        assert cr_param["cr_beta"] == 0.25
        assert cr_param["zx_rotation_rate"] == 0.005
        assert cr_param["ramptime"] == 16.0

    def test_partial_context_group_fails_explicitly(self) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            "hpi_amplitude": ParameterModel(value=0.12),
            "hpi_duration": ParameterModel(value=None),
        }

        with pytest.raises(ValueError, match="hpi_duration"):
            task._restore_qubit_pulse_context(MagicMock(), "0")

    def test_replaces_existing_cr_context_with_qdash_values(self, caplog: Any) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            name: ParameterModel(value=value)
            for name, value in {
                "cr_duration": 192.0,
                "cr_amplitude": 0.2,
                "cr_phase": 0.1,
                "cr_beta": 0.25,
                "cancel_amplitude": 0.03,
                "cancel_phase": -0.2,
                "cancel_beta": 0.0,
                "rotary_amplitude": 0.04,
                "zx_rotation_rate": 0.005,
                "cr_ramptime": 16.0,
                "zx90_gate_time": 192.0,
            }.items()
        }
        exp = MagicMock()
        exp.get_qubit_label.side_effect = lambda qid: f"Q0{qid}"
        existing_context = {"duration": 96.0, "cr_beta": 0.25}
        exp.calib_note.get_cr_param.return_value = existing_context
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_cr_context(backend, "0-1")

        exp.calib_note.get_cr_param.assert_called_once_with("Q00-Q01")
        restored_context = exp.calib_note.update_cr_param.call_args.args[1]
        assert restored_context["duration"] == 192.0
        assert restored_context["cr_beta"] == 0.25
        assert "Replacing Qubex CR context for Q00-Q01" in caplog.text

    def test_restores_cr_context_when_qubex_context_is_missing(self) -> None:
        task = ConcreteQubexTask()
        task.input_parameters = {
            name: ParameterModel(value=value)
            for name, value in {
                "cr_duration": 192.0,
                "cr_amplitude": 0.2,
                "cr_phase": 0.1,
                "cr_beta": 0.25,
                "cancel_amplitude": 0.03,
                "cancel_phase": -0.2,
                "cancel_beta": 0.0,
                "rotary_amplitude": 0.04,
                "zx_rotation_rate": 0.005,
                "cr_ramptime": 16.0,
                "zx90_gate_time": 192.0,
            }.items()
        }
        exp = MagicMock()
        exp.get_qubit_label.side_effect = lambda qid: f"Q0{qid}"
        exp.calib_note.get_cr_param.return_value = None
        backend = MagicMock()
        backend.get_instance.return_value = exp

        task._restore_cr_context(backend, "0-1")

        restored_context = exp.calib_note.update_cr_param.call_args.args[1]
        assert restored_context["duration"] == 192.0
        assert restored_context["cr_beta"] == 0.25
        assert restored_context["ramptime"] == 16.0
