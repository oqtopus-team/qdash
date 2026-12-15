"""A backend without Qubex concepts needs only a name, ``connect()`` and ``get_instance()``."""

from __future__ import annotations

from typing import get_type_hints

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendSessionConfig,
    BaseBackend,
    BeforeTaskRunHook,
    CalibrationNoteCapability,
    ConfigPersistenceCapability,
    SessionModeCapability,
    WiringCapability,
)


class MinimalBackend(BaseBackend):
    name = "minimal_lab"

    def __init__(self, config: BackendSessionConfig) -> None:
        self.config = config
        self.instance: object | None = None

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def get_instance(self) -> object:
        return self.instance


def test_a_session_config_needs_only_the_chip_id() -> None:
    config: BackendSessionConfig = {"chip_id": "lab-chip"}

    assert BackendSessionConfig.__required_keys__ == {"chip_id"}
    assert config == {"chip_id": "lab-chip"}


def test_every_session_config_key_resolves_at_runtime() -> None:
    hints = get_type_hints(BackendSessionConfig, include_extras=True)

    assert (
        set(hints)
        == BackendSessionConfig.__required_keys__ | BackendSessionConfig.__optional_keys__
    )


def test_a_full_execution_session_config_still_type_checks() -> None:
    config: BackendSessionConfig = {
        "chip_id": "64Qv1",
        "task_type": "qubit",
        "username": "alice",
        "qids": ["0", "1"],
        "note_path": "/calib/calib_note/manager.json",
        "classifier_dir": "/classifier",
        "project_id": None,
        "readout_duration": 512.0,
        "muxes": [0],
        "configuration_mode": "ge-cr-cr",
        "backend_options": {"key": "value"},
    }

    assert MinimalBackend(config).config["qids"] == ["0", "1"]


def test_a_minimal_backend_gets_no_op_defaults() -> None:
    backend = MinimalBackend({"chip_id": "lab-chip"})

    backend.connect()
    backend.disconnect()

    assert backend.get_instance() is not None
    assert backend.is_connected is False
    assert backend.version() == "unknown"
    assert backend.get_qubit_calibration_data("0") == {}
    assert backend.get_task_result_parameters("task") is None


def test_a_minimal_backend_offers_no_optional_capability() -> None:
    backend = MinimalBackend({"chip_id": "lab-chip"})

    assert backend.get_capabilities() == ()
    for capability_type in (
        CalibrationNoteCapability,
        ConfigPersistenceCapability,
        SessionModeCapability,
        BeforeTaskRunHook,
        WiringCapability,
    ):
        assert backend.get_capability(capability_type) is None
        assert not backend.has_capability(capability_type)
