"""QbloxBackend contract, capabilities, preflight, lazy imports, and the core boundary."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import hardware_documents
from isolation import imported_modules
from task_helpers import StoredCalibration, execute

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BeforeTaskRunHook,
    ConfigSyncCapability,
    ParameterExportCapability,
    SharedResourceCapability,
    VerifiedParamsUpdater,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_qblox.backend import (
    InstrumentBusyError,
    InstrumentLease,
    NativeConfigError,
    QbloxBackend,
    QuantumDeviceExportCapability,
    QuantumDeviceExporter,
    SharedInstrumentCapability,
)
from qdash_qblox.plugin import PLUGIN, REQUIRED_SDK_API_VERSION
from qdash_qblox.tasks.one_qubit_coarse import CheckRabi

SRC = Path(__file__).resolve().parents[1] / "src" / "qdash_qblox"
QBLOX_MODULES = {"qblox_scheduler", "qblox_instruments", "qcodes", "qblox_applications"}


def test_backend_passes_the_registry_contract():
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    assert registry.validate_backend_name(QbloxBackend.name) == "qblox"
    assert registry.validate_backend_target("qblox", QbloxBackend) is QbloxBackend
    assert QbloxBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION == "1.3.0"
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


def test_importing_every_module_never_imports_the_qblox_software():
    modules = imported_modules(
        """
        import qdash_qblox
        import qdash_qblox.plugin
        import qdash_qblox.backend
        import qdash_qblox.backend.runtime
        import qdash_qblox.analysis.fitting
        import qdash_qblox.analysis.plotting
        import qdash_qblox.tasks
        import qdash_qblox.tasks.schedules
        import qdash_qblox.replay_fixtures
        import qdash_qblox.configs
        """
    )
    assert not modules & QBLOX_MODULES


def _qdash_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
    return {name for name in found if name == "qdash" or name.startswith("qdash.")}


def test_plugin_modules_import_only_the_plugin_sdk_from_qdash():
    templates = SRC / "templates"
    for path in SRC.rglob("*.py"):
        imports = _qdash_imports(path)
        if path.is_relative_to(templates):
            assert imports <= {"qdash.calibration", "qdash.workflow"}, path
        else:
            assert all(name.startswith("qdash.plugin_sdk") for name in imports), (path, imports)


def test_capabilities_describe_coordination_and_preflight_but_no_export_by_default(make_backend):
    backend = make_backend("hardware", lock_dir="/shared/locks", lock_scope="session")
    shared = backend.get_capability(SharedInstrumentCapability)
    assert shared == SharedInstrumentCapability(
        resource_keys=("ip-192.0.2.10",),
        instrument_key="ip-192.0.2.10",
        mode="hardware",
        lock_scope="session",
        lock_timeout_s=5.0,
        connect_timeout_s=60.0,
        result_timeout_s=600.0,
        cross_process=True,
    )
    assert backend.get_capability(SharedResourceCapability) == shared
    assert backend.get_capability(BeforeTaskRunHook) is not None
    assert backend.get_capability(ParameterExportCapability) is None
    assert backend.get_capability(ConfigSyncCapability) is None
    assert backend.get_capability(WiringCapability) is None


def test_export_is_offered_only_when_configured(make_backend, tmp_path):
    target = tmp_path / "exported.json"
    backend = make_backend("dummy", quantum_device_export=str(target))
    capability = backend.get_capability(ParameterExportCapability)
    assert isinstance(capability, QuantumDeviceExportCapability)
    assert backend.get_capability(ConfigSyncCapability) is None
    updater = capability.create_params_updater("qblox-chip")
    assert isinstance(updater, VerifiedParamsUpdater)
    assert isinstance(updater, QuantumDeviceExporter)
    assert updater.target == target


def test_the_preflight_hook_refuses_an_element_that_is_not_ready(make_backend, hardware_options):
    device = hardware_options["quantum_device"]
    device["elements"]["q1"]["rxy"]["amp180"] = float("nan")
    backend = make_backend("hardware", quantum_device=device)
    hook = backend.get_capability(BeforeTaskRunHook)
    hook.before_task_run("CheckRabi", "0")
    with pytest.raises(NativeConfigError, match=r"q1\.rxy\.amp180"):
        hook.before_task_run("CheckRabi", "1")
    with pytest.raises(NativeConfigError, match="'q9'"):
        hook.before_task_run("CheckRabi", "9")
    # Coupling targets are not device elements.
    hook.before_task_run("CheckCZ", "0-1")


def test_a_task_on_an_unready_element_fails_before_anything_runs(
    make_backend, hardware_options, fake_qblox
):
    device = hardware_options["quantum_device"]
    device["elements"]["q1"]["clock_freqs"]["f01"] = -5.0
    backend = make_backend("hardware", quantum_device=device)
    backend.bind_calibration_data_provider(StoredCalibration())
    with pytest.raises(NativeConfigError, match="must be positive"):
        execute(CheckRabi(), backend, qid="1")
    assert all(agent.runs == [] for agent in fake_qblox.FakeHardwareAgent.instances)


def test_preflight_reports_without_touching_instruments(make_backend, fake_qblox):
    backend = make_backend("hardware")
    assert backend.preflight() == []
    assert backend.preflight(["0", "5"]) == [
        (
            "QDash target '5' maps to device element 'q5', which quantum device <inline> does not "
            "define; it defines q0, q1"
        )
    ]
    assert fake_qblox.FakeHardwareAgent.instances == []


def test_connect_is_idempotent_and_disconnect_rereads_the_files(make_backend, fake_qblox):
    backend = make_backend("dummy")
    backend.connect()
    backend.connect()
    assert len(fake_qblox.FakeHardwareAgent.instances) == 1
    first = backend.native_config
    backend.disconnect()
    assert not backend.is_connected
    assert backend.native_config is not first


def test_unknown_options_fail_when_the_backend_is_built():
    with pytest.raises(ValueError, match="mode must be set explicitly"):
        QbloxBackend({"backend_options": {}})


def _renamed_cluster(name: str) -> dict[str, Any]:
    hardware, _ = hardware_documents()
    return json.loads(json.dumps(hardware).replace("cluster0", name))


def _with_second_cluster(ip: str) -> dict[str, Any]:
    hardware, _ = hardware_documents()
    second = json.loads(json.dumps(hardware["hardware_description"]["cluster0"]))
    second["ip"] = ip
    hardware["hardware_description"]["cluster1"] = second
    return hardware


def test_two_names_for_one_cluster_address_share_one_lock(make_backend):
    first = make_backend("hardware", lock_scope="session")
    alias = make_backend(
        "hardware",
        hardware_config=_renamed_cluster("alias"),
        lock_scope="session",
        lock_timeout_s=0.05,
    )
    respelled = _renamed_cluster("other")
    respelled["hardware_description"]["other"]["ip"] = " 192.0.2.10 "
    spelled = make_backend("hardware", hardware_config=respelled)
    assert first.native_config.lock_keys("hardware") == ("ip-192.0.2.10",)
    assert alias.native_config.lock_keys("hardware") == ("ip-192.0.2.10",)
    assert spelled.native_config.lock_keys("hardware") == ("ip-192.0.2.10",)

    first.connect()
    try:
        with pytest.raises(InstrumentBusyError, match=r"ip-192\.0\.2\.10"):
            alias.connect()
        assert not alias.is_connected
    finally:
        first.disconnect()
    alias.connect()
    alias.disconnect()


def test_overlapping_cluster_sets_exclude_each_other(make_backend):
    pair = make_backend(
        "hardware", hardware_config=_with_second_cluster("192.0.2.11"), lock_scope="session"
    )
    single = make_backend("hardware", lock_scope="session", lock_timeout_s=0.05)
    assert pair.native_config.lock_keys("hardware") == ("ip-192.0.2.10", "ip-192.0.2.11")
    assert single.native_config.lock_keys("hardware") == ("ip-192.0.2.10",)

    pair.connect()
    try:
        with pytest.raises(InstrumentBusyError):
            single.connect()
    finally:
        pair.disconnect()
    single.connect()
    pair_waiting = make_backend(
        "hardware",
        hardware_config=_with_second_cluster("192.0.2.11"),
        lock_scope="session",
        lock_timeout_s=0.05,
    )
    try:
        with pytest.raises(InstrumentBusyError):
            pair_waiting.connect()
    finally:
        single.disconnect()


def test_disconnect_never_stops_a_cluster_another_execution_holds(make_backend, fake_qblox):
    backend = make_backend("hardware", lock_timeout_s=0.05)
    backend.connect()
    [agent] = fake_qblox.FakeHardwareAgent.instances
    cluster = agent.clusters["cluster0"]
    other = InstrumentLease("ip-192.0.2.10", timeout_s=1.0, poll_interval_s=0.01)
    other.acquire()
    try:
        with pytest.raises(InstrumentBusyError):
            backend.disconnect()
        assert agent.instrument_coordinator.stops == 0
        assert cluster.closed is False
        assert backend.is_connected
    finally:
        other.release()
    backend.disconnect()
    assert agent.instrument_coordinator.stops == 1
    assert cluster.closed is True
    assert not backend.is_connected


def test_connect_refuses_an_invalid_device_element_before_touching_hardware(
    make_backend, fake_qblox
):
    _, device = hardware_documents()
    device["elements"]["q0"]["clock_freqs"]["f01"] = None
    backend = make_backend("hardware", quantum_device=device)
    assert any("f01" in problem for problem in backend.preflight())
    with pytest.raises(NativeConfigError, match="f01"):
        backend.connect()
    assert fake_qblox.FakeHardwareAgent.instances == []
    assert not backend.is_connected


def test_connect_checks_only_the_mapped_elements_when_a_qubit_map_is_set(make_backend, fake_qblox):
    _, device = hardware_documents()
    device["elements"]["q1"]["clock_freqs"]["f01"] = None
    backend = make_backend("hardware", quantum_device=device, qubit_map={"0": "q0"})
    backend.connect()
    assert backend.is_connected
    backend.disconnect()
