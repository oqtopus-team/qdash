"""LabOneQBackend contract, capabilities, lifecycle, preflight, and qubit resolution."""

from __future__ import annotations

import threading
from importlib.util import find_spec

import pytest
from helpers import device_setup

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, SharedResourceCapability, WiringCapability
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_laboneq.backend import (
    LabOneQBackend,
    LabOneQConfigError,
    LabOneQSession,
    LabOneQSetupCapability,
    PreflightError,
    SetupBusyError,
)
from qdash_laboneq.plugin import PLUGIN, REQUIRED_SDK_API_VERSION


def test_backend_passes_the_registry_contract() -> None:
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    assert registry.validate_backend_name(LabOneQBackend.name) == "laboneq"
    assert registry.validate_backend_target("laboneq", LabOneQBackend) is LabOneQBackend
    assert LabOneQBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


@pytest.mark.parametrize("mode", ["emulation", "hardware"])
def test_capabilities_name_the_mode_and_the_setup(make_backend, mode) -> None:
    backend = make_backend(mode, lock_scope="session", lock_dir="/shared/locks")
    [setup] = [c for c in backend.get_capabilities() if isinstance(c, LabOneQSetupCapability)]
    assert setup.mode == mode
    assert setup.lock_scope == "session"
    assert setup.cross_process is True
    expected = (
        "emulation/test_setup" if mode == "emulation" else "dataserver.lab.test:8004/test_setup"
    )
    assert setup.setup_key == expected
    assert not any(isinstance(c, WiringCapability) for c in backend.get_capabilities())
    assert backend.get_capability(SharedResourceCapability) == setup
    assert setup.resource_keys == backend.lock_keys()
    assert setup.lock_keys == setup.resource_keys
    assert setup.resource_keys
    assert setup.lock_timeout_s == 5.0


def test_invalid_options_fail_at_construction() -> None:
    with pytest.raises(LabOneQConfigError, match="mode must be set explicitly"):
        LabOneQBackend({"backend_options": {}})


def test_connect_is_idempotent_and_disconnect_closes(make_backend, lab) -> None:
    backend = make_backend()
    assert not backend.is_connected
    backend.connect()
    backend.connect()
    assert backend.is_connected
    assert isinstance(backend.get_instance(), LabOneQSession)
    assert len(lab.connects) == 1
    assert "fake-laboneq" in backend.version()
    backend.disconnect()
    backend.disconnect()
    assert not backend.is_connected
    assert lab.disconnects == 1


def test_a_failed_preflight_stops_connect_before_laboneq_is_touched(make_backend, lab) -> None:
    backend = make_backend(qubit_map={"0": "q7"})
    with pytest.raises(PreflightError, match="q7"):
        backend.connect()
    assert lab.connects == []


def test_a_failed_connect_can_be_retried(make_backend, lab) -> None:
    backend = make_backend()
    lab.fail_connect = ConnectionError("Data Server unreachable")
    with pytest.raises(ConnectionError):
        backend.connect()
    assert not backend.is_connected
    lab.fail_connect = None
    backend.connect()
    assert backend.is_connected
    backend.disconnect()


def test_a_failed_run_reconnects_on_the_next_one(make_backend, lab) -> None:
    from fake_laboneq import request

    backend = make_backend("hardware")
    lab.fail_run = RuntimeError("sequencer error")
    with pytest.raises(RuntimeError, match="sequencer error"):
        backend.run_experiment(request())
    assert lab.disconnects == 1
    lab.fail_run = None
    result = backend.run_experiment(request())
    assert result.origin == "hardware"
    assert len(lab.connects) == 2
    backend.disconnect()


def test_session_scope_waits_for_another_backend_on_the_same_setup(make_backend) -> None:
    holder = make_backend("hardware", lock_scope="session")
    holder.connect()
    waiter = make_backend("hardware", lock_scope="session", lock_timeout_s=0.05)
    with pytest.raises(SetupBusyError, match=r"dataserver/dataserver\.lab\.test:8004"):
        waiter.connect()
    # Emulation of the same setup name never waits for hardware.
    emulated = make_backend("emulation", lock_scope="session")
    emulated.connect()
    emulated.disconnect()
    holder.disconnect()
    waiter.connect()
    waiter.disconnect()


def test_resolve_qubit_checks_the_quantum_element(make_backend) -> None:
    backend = make_backend(qubit_map={"5": "q1"})
    assert backend.resolve_qubit("0") == "q0"
    assert backend.resolve_qubit("5") == "q1"
    assert backend.resolve_qubit("q1") == "q1"
    with pytest.raises(LabOneQConfigError, match="no quantum element"):
        backend.resolve_qubit("3")


def test_concurrent_connects_open_one_session(make_backend, lab) -> None:
    backend = make_backend()
    threads = [threading.Thread(target=backend.connect) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(lab.connects) == 1
    backend.disconnect()


@pytest.mark.skipif(find_spec("laboneq") is not None, reason="laboneq is installed")
def test_connecting_without_the_extra_names_it() -> None:
    from helpers import backend_options

    backend = LabOneQBackend({"backend_options": backend_options()})
    with pytest.raises(ImportError, match="backend extra"):
        backend.connect()


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"setup_name": "renamed"}, id="another-setup-name"),
        pytest.param({"server_host": " DataServer.LAB.test. "}, id="host-spelling"),
        pytest.param(
            {
                "server_host": "other-dataserver.lab.test",
                "device_setup": device_setup("DEV12001", "DEV19999"),
            },
            id="shared-instrument",
        ),
    ],
)
def test_the_lock_covers_the_hardware_however_the_setup_is_named(
    make_backend, overrides: dict[str, object]
) -> None:
    holder = make_backend("hardware", lock_scope="session")
    holder.connect()
    try:
        waiter = make_backend("hardware", lock_scope="session", lock_timeout_s=0.05, **overrides)
        with pytest.raises(SetupBusyError):
            waiter.connect()
        assert not waiter.is_connected
    finally:
        holder.disconnect()


def test_disjoint_hardware_setups_do_not_wait_for_each_other(make_backend) -> None:
    holder = make_backend("hardware", lock_scope="session")
    holder.connect()
    other = make_backend(
        "hardware",
        lock_scope="session",
        lock_timeout_s=0.05,
        server_host="other-dataserver.lab.test",
        device_setup=device_setup("DEV18888", "DEV19999"),
    )
    other.connect()
    other.disconnect()
    holder.disconnect()


def test_the_lock_keys_name_the_data_server_and_every_instrument(make_backend) -> None:
    backend = make_backend("hardware", server_host="DataServer.Lab.Test")
    assert backend.lock_keys() == (
        "dataserver/dataserver.lab.test:8004",
        "device/dev10001",
        "device/dev12001",
    )
    assert make_backend("emulation").lock_keys() == ("emulation/test_setup",)


def test_connect_replaces_a_session_a_failed_run_closed(make_backend, lab) -> None:
    from fake_laboneq import request

    backend = make_backend("hardware")
    backend.connect()
    lab.fail_run = RuntimeError("sequencer error")
    with pytest.raises(RuntimeError, match="sequencer error"):
        backend.run_experiment(request())
    lab.fail_run = None
    assert not backend.is_connected
    backend.connect()
    assert backend.is_connected
    assert len(lab.connects) == 2
    backend.disconnect()
