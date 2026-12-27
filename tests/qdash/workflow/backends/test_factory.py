"""Tests for building the session backend of a calibration execution."""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import get_type_hints
from unittest.mock import MagicMock, patch

import pytest
from typing_extensions import override

from qdash.datamodel.task import TaskResultInputParameterModel
from qdash.plugin_sdk import BackendSessionConfig, BaseBackend
from qdash.workflow.backends.adapters import to_execution_config_view
from qdash.workflow.backends.calibration_data import MongoCalibrationDataProvider
from qdash.workflow.backends.factory import (
    create_backend,
    create_backend_for_execution,
)
from qdash.workflow.engine.config import ExecutionConfig
from qdash_qubex.backend import QubexBackend

FACTORY = "qdash.workflow.backends.factory.create_backend"
BACKEND_OPTIONS = "qdash.workflow.backends.factory.get_backend_options"
BUILD_BACKEND = "qdash.workflow.backends.factory.build_backend"


def _config(
    backend_name: str,
    *,
    muxes: list[int] | None = None,
    configuration_mode: str | None = None,
) -> ExecutionConfig:
    return ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0", "1"],
        execution_id="exec-1",
        project_id="project-1",
        backend_name=backend_name,
        muxes=muxes,
        configuration_mode=configuration_mode,
    )


def test_session_config_carries_execution_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config("qubex_emulator", muxes=[3], configuration_mode="ge-ef-cr")
    backend = MagicMock()
    backend.name = "qubex_emulator"
    factory = MagicMock(return_value=backend)
    monkeypatch.setattr(FACTORY, factory)

    assert create_backend_for_execution(config, "manager-1") is backend

    kwargs = factory.call_args.kwargs
    assert kwargs["backend"] == "qubex_emulator"
    assert kwargs["mux_mapping"] is config.mux_mapping
    session = kwargs["config"]
    assert session == {
        "task_type": "qubit",
        "username": "alice",
        "qids": ["0", "1"],
        "chip_id": "chip-1",
        "project_id": "project-1",
        "backend_options": {"muxes": [3], "configuration_mode": "ge-ef-cr"},
    }
    backend.prepare_for_execution.assert_called_once_with(
        to_execution_config_view(config), "manager-1"
    )


def test_optional_session_keys_are_omitted_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)

    create_backend_for_execution(_config("qubex_emulator"), "manager-1")

    session = factory.call_args.kwargs["config"]
    assert "default_run_parameters" not in session
    assert "backend_options" not in session


def test_backend_options_reach_the_session_config(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)
    config = _config("custom")
    config.backend_options = {"rack": "B", "shots_cap": 1024}

    create_backend_for_execution(config, "manager-1")

    session = factory.call_args.kwargs["config"]
    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert session["backend_options"] is not config.backend_options


def test_shared_run_parameters_reach_the_session_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(FACTORY, factory)
    config = _config("custom")
    config.default_run_parameters = {"shots": {"value": 512, "value_type": "int"}}

    create_backend_for_execution(config, "manager-1")

    session = factory.call_args.kwargs["config"]
    assert session["default_run_parameters"] == {"shots": {"value": 512, "value_type": "int"}}
    assert session["default_run_parameters"] is not config.default_run_parameters


def test_execution_muxes_and_mode_override_backend_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment_options(monkeypatch, {"custom": {"muxes": [0], "configuration_mode": "ge-cr-cr"}})
    config = _config("custom", muxes=[2], configuration_mode="ge-ef-cr")
    config.backend_options = {"muxes": [1], "rack": "B"}

    session = _execution_session(monkeypatch, config)

    assert session["backend_options"] == {
        "muxes": [2],
        "configuration_mode": "ge-ef-cr",
        "rack": "B",
    }
    assert config.backend_options == {"muxes": [1], "rack": "B"}


def _deployment_options(
    monkeypatch: pytest.MonkeyPatch, options: dict[str, dict[str, object]]
) -> None:
    monkeypatch.setattr(BACKEND_OPTIONS, lambda name: dict(options.get(name, {})))


def _execution_session(
    monkeypatch: pytest.MonkeyPatch, config: ExecutionConfig
) -> dict[str, object]:
    """The session config an execution's backend is built with, deployment options merged."""
    built: list[dict[str, object]] = []

    def build(
        backend: str, session: Mapping[str, object], *, mux_mapping: object = None
    ) -> MagicMock:
        built.append(dict(session))
        return MagicMock(name=backend)

    monkeypatch.setattr(BUILD_BACKEND, build)
    create_backend_for_execution(config, "manager-1")
    return built[0]


def test_session_options_come_from_backend_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B"}})

    session = _execution_session(monkeypatch, _config("custom"))

    assert session["backend_options"] == {"rack": "B"}


def test_session_options_come_from_execution_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {})
    config = _config("custom")
    config.backend_options = {"shots_cap": 1024}

    session = _execution_session(monkeypatch, config)

    assert session["backend_options"] == {"shots_cap": 1024}


def test_run_options_override_backend_yaml_options(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B", "shots_cap": 512}})
    config = _config("custom")
    config.backend_options = {"shots_cap": 1024}

    session = _execution_session(monkeypatch, config)

    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert config.backend_options == {"shots_cap": 1024}


def test_session_options_are_omitted_without_any_source(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"other": {"rack": "B"}})

    session = _execution_session(monkeypatch, _config("custom"))

    assert "backend_options" not in session


def _direct_session(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, object]
) -> dict[str, object]:
    built: list[dict[str, object]] = []

    def build(
        backend: str, session: Mapping[str, object], *, mux_mapping: object = None
    ) -> MagicMock:
        built.append(dict(session))
        return MagicMock(name=backend)

    monkeypatch.setattr(BUILD_BACKEND, build)
    create_backend("custom", config)
    return built[0]


def test_create_backend_applies_backend_yaml_options(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B"}})

    session = _direct_session(monkeypatch, {"username": "alice"})

    assert session == {"username": "alice", "backend_options": {"rack": "B"}}


def test_create_backend_caller_options_override_backend_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment_options(monkeypatch, {"custom": {"rack": "B", "shots_cap": 512}})
    caller_options = {"shots_cap": 1024}
    config: dict[str, object] = {"username": "alice", "backend_options": caller_options}

    session = _direct_session(monkeypatch, config)

    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert config == {"username": "alice", "backend_options": {"shots_cap": 1024}}
    assert config["backend_options"] is caller_options


def test_create_backend_omits_options_without_any_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment_options(monkeypatch, {})
    config: dict[str, object] = {"username": "alice", "backend_options": {}}

    session = _direct_session(monkeypatch, config)

    assert session == {"username": "alice"}
    assert config == {"username": "alice", "backend_options": {}}


def test_backend_is_prepared_before_it_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config("qubex")
    backend = MagicMock()
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))

    assert create_backend_for_execution(config, "manager-1") is backend

    backend.prepare_for_execution.assert_called_once_with(
        to_execution_config_view(config), "manager-1"
    )


def test_qubex_prepare_checks_mux_layout_then_saves_note() -> None:
    config = _config("qubex")
    backend = QubexBackend({"chip_id": "chip-1", "project_id": "project-1"})
    calls = MagicMock()

    with (
        patch.object(backend, "ensure_mux_mapping_compatible", calls.ensure_mux_mapping_compatible),
        patch.object(backend, "save_note", calls.save_note),
    ):
        backend.prepare_for_execution(config, "manager-1")

    calls.ensure_mux_mapping_compatible.assert_called_once_with()
    calls.save_note.assert_called_once_with(
        username="alice",
        chip_id="chip-1",
        calib_dir=config.calib_data_path,
        execution_id="exec-1",
        task_manager_id="manager-1",
        project_id="project-1",
    )
    assert [c[0] for c in calls.method_calls] == [
        "ensure_mux_mapping_compatible",
        "save_note",
    ]


def test_backend_session_config_keys_resolve_at_runtime() -> None:
    hints = get_type_hints(BackendSessionConfig, include_extras=True)

    assert (
        set(hints)
        == BackendSessionConfig.__required_keys__ | BackendSessionConfig.__optional_keys__
    )
    assert BackendSessionConfig.__required_keys__ == {"chip_id"}
    assert BackendSessionConfig.__optional_keys__ == {
        "task_type",
        "username",
        "qids",
        "project_id",
        "default_run_parameters",
        "backend_options",
    }


class _RecordingBackend(BaseBackend):
    """A backend that records the calibration reader bound before it prepares."""

    name = "recording"

    def __init__(self, config: Mapping[str, object]) -> None:
        self.provider_at_prepare: object = None

    @override
    def connect(self) -> None: ...

    @override
    def disconnect(self) -> None: ...

    @property
    @override
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "recording"

    @override
    def get_instance(self) -> object:
        return self

    @override
    def prepare_for_execution(self, config: object, task_manager_id: str) -> None:
        self.provider_at_prepare = self._calibration_data_provider


def test_execution_binds_the_chip_calibration_reader_before_prepare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _RecordingBackend({})
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))

    create_backend_for_execution(_config("recording"), "manager-1")

    provider = backend.provider_at_prepare
    assert isinstance(provider, MongoCalibrationDataProvider)
    assert (provider.project_id, provider.chip_id) == ("project-1", "chip-1")


def test_bound_reader_returns_the_project_chip_calibration() -> None:
    qubits = MagicMock()
    qubits.get_calibration_data.return_value = {"t1": {"value": 40.0, "unit": "μs"}}
    couplings = MagicMock()
    couplings.get_calibration_data.return_value = {"zx90_gate_fidelity": {"value": 0.99}}
    backend = _RecordingBackend({})
    backend.bind_calibration_data_provider(
        MongoCalibrationDataProvider(
            project_id="project-1", chip_id="chip-1", qubits=qubits, couplings=couplings
        )
    )

    assert backend.get_qubit_calibration_data("0") == {"t1": {"value": 40.0, "unit": "μs"}}
    assert backend.get_coupling_calibration_data("0-1") == {"zx90_gate_fidelity": {"value": 0.99}}
    qubits.get_calibration_data.assert_called_once_with(
        project_id="project-1", chip_id="chip-1", qid="0"
    )
    couplings.get_calibration_data.assert_called_once_with(
        project_id="project-1", chip_id="chip-1", qid="0-1"
    )


def test_bound_reader_returns_the_project_task_result_parameters() -> None:
    task_results = MagicMock()
    task_results.find.return_value = [
        SimpleNamespace(
            input_parameters={
                "readout_duration": TaskResultInputParameterModel(value=512.0, unit="ns")
            },
            run_parameters={"readout_duration": {"value": 1024.0, "unit": "ns"}},
        )
    ]
    backend = _RecordingBackend({})
    backend.bind_calibration_data_provider(
        MongoCalibrationDataProvider(
            project_id="project-1", chip_id="chip-1", task_results=task_results
        )
    )

    parameters = backend.get_task_result_parameters("rabi-task")

    assert parameters is not None
    assert parameters["run_parameters"] == {"readout_duration": {"value": 1024.0, "unit": "ns"}}
    assert parameters["input_parameters"]["readout_duration"]["value"] == 512.0
    task_results.find.assert_called_once_with(
        {"project_id": "project-1", "task_id": "rabi-task"}, limit=1
    )


def test_bound_reader_has_no_parameters_for_an_unknown_task_result() -> None:
    task_results = MagicMock()
    task_results.find.return_value = []
    provider = MongoCalibrationDataProvider(
        project_id="project-1", chip_id="chip-1", task_results=task_results
    )

    assert provider.get_task_result_parameters("missing") is None


def test_execution_without_a_project_binds_no_calibration_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _RecordingBackend({})
    monkeypatch.setattr(FACTORY, MagicMock(return_value=backend))
    config = _config("recording")
    config.project_id = None

    create_backend_for_execution(config, "manager-1")

    assert backend.provider_at_prepare is None
    assert backend.get_qubit_calibration_data("0") == {}


def test_session_config_holds_no_calibration_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock(return_value=_RecordingBackend({}))
    monkeypatch.setattr(FACTORY, factory)

    create_backend_for_execution(_config("recording"), "manager-1")

    session = factory.call_args.kwargs["config"]
    assert not any(isinstance(value, MongoCalibrationDataProvider) for value in session.values())


def test_an_execution_merges_the_deployment_options_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[str] = []

    def options(name: str) -> dict[str, object]:
        lookups.append(name)
        return {"rack": "B", "shots_cap": 512}

    monkeypatch.setattr(BACKEND_OPTIONS, options)
    built = MagicMock(return_value=MagicMock(name="backend"))
    monkeypatch.setattr(BUILD_BACKEND, built)
    config = _config("custom")
    config.backend_options = {"shots_cap": 1024}

    create_backend_for_execution(config, "manager-1")

    assert lookups == ["custom"]
    session = built.call_args.args[1]
    assert session["backend_options"] == {"rack": "B", "shots_cap": 1024}
    assert config.backend_options == {"shots_cap": 1024}
