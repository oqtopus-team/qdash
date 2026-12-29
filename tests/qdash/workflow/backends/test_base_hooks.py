"""Tests for the default lifecycle hooks of BaseBackend and the bundled backends."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseBackend,
    BeforeTaskRunHook,
    CalibrationNoteCapability,
    ConfigSyncCapability,
    ParameterExportCapability,
    SessionModeCapability,
    SharedResourceCapability,
    VerifiedParamsUpdater,
    WiringCapability,
)
from qdash.repository.plugin_services import ensure_server_services
from qdash.workflow.backends.adapters import (
    backend_config_sync,
    backend_params_updater,
    resolve_backend_capability,
    resolve_backend_class_capability,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.backend.capabilities import QubexCalibrationNotes, QubexParameterExport
from qdash_qubex.backend.params_updater import QubexParamsUpdater
from qdash_qubex_emulator.backend import QubexEmulatorBackend

# Hooks that moved from BaseBackend to the opt-in capabilities before SDK 1.0.0.
_QUBEX_SPECIFIC_HOOKS = (
    "save_note",
    "update_note",
    "config_repository_layout",
    "supports_config_sync",
    "synced_config_layout",
    "create_params_updater",
    "default_configuration_mode",
    "task_configuration_mode",
    "before_task_run",
    "requires_mux_mapping",
    "validate_mux_mapping",
    "default_wiring_config_path",
    "resource_wiring_path",
)


class _MinimalBackend(BaseBackend):
    name = "minimal"

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "0"

    def get_instance(self) -> object:
        return object()


def _task(backend: str) -> Any:
    return cast("Any", SimpleNamespace(backend=backend))


def test_base_backend_accepts_only_its_own_tasks_by_default() -> None:
    backend = _MinimalBackend()

    assert backend.accepts_task(_task("minimal"))
    assert not backend.accepts_task(_task("qubex"))


def test_base_backend_has_no_params_updater_and_no_op_preparation() -> None:
    backend = _MinimalBackend()

    assert backend_params_updater(backend, "chip-1") is None
    backend.prepare_for_execution(cast("Any", None), "manager-1")


@pytest.mark.parametrize("hook", _QUBEX_SPECIFIC_HOOKS)
def test_base_backend_declares_no_qubex_specific_hook(hook: str) -> None:
    assert not hasattr(BaseBackend, hook)


def test_a_minimal_backend_offers_no_capability() -> None:
    backend = _MinimalBackend()

    for capability_type in (
        CalibrationNoteCapability,
        ConfigSyncCapability,
        ParameterExportCapability,
        SessionModeCapability,
        SharedResourceCapability,
        BeforeTaskRunHook,
        WiringCapability,
    ):
        assert resolve_backend_capability(backend, capability_type) is None
        assert resolve_backend_class_capability(_MinimalBackend, capability_type) is None


def test_qubex_backend_binds_notes_and_params_files_to_the_instance() -> None:
    ensure_server_services()
    backend = QubexBackend({"chip_id": "chip-1"})

    notes = resolve_backend_capability(backend, CalibrationNoteCapability)
    parameter_export = resolve_backend_capability(backend, ParameterExportCapability)
    config_sync = resolve_backend_capability(backend, ConfigSyncCapability)
    assert notes is not None
    assert parameter_export is not None
    assert config_sync is not None
    assert isinstance(notes, QubexCalibrationNotes)
    assert notes.backend is backend
    assert isinstance(parameter_export, QubexParameterExport)
    assert parameter_export.backend is backend
    assert config_sync.synced_config_root() is not None
    assert resolve_backend_capability(backend, BeforeTaskRunHook) is None
    # Notes need a connected instance, so the class offers none.
    assert resolve_backend_class_capability(QubexBackend, CalibrationNoteCapability) is None


def test_qubex_emulator_keeps_its_hook_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path

    monkeypatch.setenv("QUBEX_CONFIGURATION_MODE", "ge-ef-cr")
    backend = QubexEmulatorBackend({"chip_id": "chip-1"})
    wiring = resolve_backend_class_capability(QubexEmulatorBackend, WiringCapability)
    session_mode = resolve_backend_class_capability(QubexEmulatorBackend, SessionModeCapability)
    assert wiring is not None
    assert session_mode is not None

    # Any MUX layout, the Qubex-compatible wiring, and the deployment's control layout.
    assert wiring.requires_mux_mapping is False
    assert wiring.validate_mux_mapping(cast("Any", None)) is None
    assert wiring.wiring_config_path("chip-1") == get_qubex_paths().wiring_yaml("chip-1")
    assert wiring.resource_wiring_path("chip-1") == qubex_wiring_path("chip-1")
    assert session_mode.default_mode == "ge-ef-cr"
    assert session_mode.task_mode("CheckEFChevron") is None
    # Params files but no configuration repository sync, and no calibration note.
    assert backend_config_sync(QubexEmulatorBackend) is None
    assert resolve_backend_capability(backend, CalibrationNoteCapability) is None
    assert resolve_backend_capability(backend, BeforeTaskRunHook) is not None


@pytest.mark.parametrize("backend_class", [QubexBackend, QubexEmulatorBackend])
@pytest.mark.parametrize(
    ("task_backend", "accepted"), [("qubex", True), ("qubex_emulator", True), ("x", False)]
)
def test_qubex_compatible_backends_accept_qubex_and_emulator_tasks(
    backend_class: type[BaseBackend], task_backend: str, accepted: bool
) -> None:
    backend = cast("Any", backend_class)({"chip_id": "chip-1"})

    assert backend.accepts_task(_task(task_backend)) is accepted


@pytest.mark.parametrize("backend_class", [QubexBackend, QubexEmulatorBackend])
def test_qubex_compatible_backends_write_qubex_params(backend_class: type[BaseBackend]) -> None:
    # The Qubex params updater reads QDash services, which a worker installs at startup.
    ensure_server_services()
    backend = cast("Any", backend_class)({"chip_id": "chip-1"})

    updater = backend_params_updater(backend, "chip-1")
    assert isinstance(updater, QubexParamsUpdater)
    # Agent candidate apply needs the verified-change operations.
    assert isinstance(updater, VerifiedParamsUpdater)
