"""A backend without Qubex concepts needs only a name and ``connect()``."""

from __future__ import annotations

from typing import get_type_hints

from typing_extensions import override

from qdash.plugin_sdk import (
    BackendSessionConfig,
    BaseBackend,
    BeforeTaskRunHook,
    CalibrationNoteCapability,
    ConfigSyncCapability,
    ParameterExportCapability,
    SessionModeCapability,
    SharedResourceCapability,
    WiringCapability,
)
from qdash.plugin_sdk.testing import assert_backend_conforms, assert_backend_thread_safe


class MinimalBackend(BaseBackend):
    name = "minimal_lab"

    def __init__(self, config: BackendSessionConfig) -> None:
        self.config = config

    @override
    def connect(self) -> None:
        pass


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
        "project_id": None,
        "default_run_parameters": {"shots": {"value": 1024, "value_type": "int"}},
        "backend_options": {"muxes": [0], "configuration_mode": "ge-cr-cr"},
    }

    assert MinimalBackend(config).config["qids"] == ["0", "1"]


def test_a_minimal_backend_gets_no_op_defaults() -> None:
    backend = MinimalBackend({"chip_id": "lab-chip"})

    backend.connect()
    backend.disconnect()

    assert backend.version() == "unknown"
    assert backend.get_qubit_calibration_data("0") == {}
    assert backend.get_task_result_parameters("task") is None


def test_a_minimal_backend_offers_no_optional_capability() -> None:
    backend = MinimalBackend({"chip_id": "lab-chip"})

    assert backend.get_capabilities() == ()
    for capability_type in (
        CalibrationNoteCapability,
        ConfigSyncCapability,
        ParameterExportCapability,
        SessionModeCapability,
        BeforeTaskRunHook,
        SharedResourceCapability,
        WiringCapability,
    ):
        assert backend.get_capability(capability_type) is None
        assert not backend.has_capability(capability_type)


def test_the_contract_requires_only_connect() -> None:
    assert BaseBackend.__abstractmethods__ == {"connect"}
    for backend_owned in ("get_instance", "is_connected"):
        assert not hasattr(BaseBackend, backend_owned)


def test_a_minimal_backend_passes_the_conformance_kit() -> None:
    assert_backend_conforms(MinimalBackend({"chip_id": "lab-chip"}), expected_name="minimal_lab")
    assert_backend_thread_safe(
        lambda: MinimalBackend({"chip_id": "lab-chip"}), expected_name="minimal_lab"
    )
