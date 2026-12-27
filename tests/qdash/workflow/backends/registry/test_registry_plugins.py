"""Backend registry tests: concurrent discovery and backends contributed by plugins."""

import sys
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import BaseBackend, ServicesUnavailableError, get_services
from qdash.plugin_sdk.runtime import clear_services, install_services
from qdash.repository.plugin_services import ServerServices
from qdash.workflow.backends import registry
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    available_backends,
    register_backend,
)
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from tests.qdash.workflow.backends.registry._support import (
    ADAPTERS,
    FROM_MY_LAB,
    CustomBackend,
    InstallPlugins,
    MuxAwareBackend,
    WriteBackendYaml,
)


@pytest.fixture
def frequent_thread_switches() -> Iterator[None]:
    # Switch threads as often as possible so an unguarded dict iteration overlaps a write.
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


@pytest.mark.usefixtures("frequent_thread_switches")
def test_concurrent_registration_and_discovery_do_not_race(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml({"from_yaml": {"adapter": f"{ADAPTERS}:CustomBackend"}})
    names = [f"plugin_{i}" for i in range(1000)]
    start = threading.Barrier(4)

    def register_all(offset: int) -> None:
        start.wait()
        for name in names[offset::2]:
            register_backend(name, CustomBackend)

    def discover_repeatedly() -> None:
        start.wait()
        for _ in range(500):
            available_backends()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(register_all, 0),
            pool.submit(register_all, 1),
            pool.submit(discover_repeatedly),
            pool.submit(discover_repeatedly),
        ]
        for future in futures:
            future.result()

    assert available_backends() == tuple(sorted([*names, "from_yaml", "qubex", "qubex_emulator"]))


def test_plugin_backend_is_discovered_and_built(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    mapping = MagicMock()

    backend = create_backend("plugin", {"chip_id": "chip-1"}, mux_mapping=mapping)

    assert available_backends() == ("plugin", "qubex", "qubex_emulator")
    assert isinstance(backend, MuxAwareBackend)
    assert backend.mux_mapping is mapping
    assert registry.backend_class("plugin") is MuxAwareBackend


def test_plugin_factory_reports_base_backend_class(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:make_custom"}))

    backend = create_backend("plugin", {})

    assert registry.backend_class("plugin") is BaseBackend
    assert isinstance(backend, CustomBackend)
    assert backend.config == {"from_factory": True}


def test_plugin_adapter_module_is_imported_only_when_selected(
    install_plugins: InstallPlugins, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_lazy_plugin_backend_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n\n"
        "class LazyBackend(QubexEmulatorBackend):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    install_plugins(("my-lab", {"lazy": f"{module}:LazyBackend"}))

    try:
        assert available_backends() == ("lazy", "qubex", "qubex_emulator")
        assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
        assert module not in sys.modules

        assert registry.backend_class("lazy").__name__ == "LazyBackend"
        assert module in sys.modules
    finally:
        sys.modules.pop(module, None)


@pytest.fixture
def no_services() -> Iterator[None]:
    """Start a test with no server services installed, as a fresh process does."""
    try:
        previous = get_services()
    except ServicesUnavailableError:
        previous = None
    clear_services()
    yield
    if previous is None:
        clear_services()
    else:
        install_services(previous)


@pytest.mark.usefixtures("no_services")
def test_backend_class_installs_server_services_before_importing_the_adapter(
    install_plugins: InstallPlugins, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = f"qdash_services_plugin_backend_{uuid.uuid4().hex}"
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / f"{module}.py").write_text(
        "from qdash.plugin_sdk import get_services\n"
        "from qdash_qubex_emulator.backend import QubexEmulatorBackend\n\n"
        "SERVICES = get_services()\n\n\n"
        "class ServicesBackend(QubexEmulatorBackend):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(plugin_dir))
    install_plugins(("my-lab", {"needs_services": f"{module}:ServicesBackend"}))

    try:
        assert registry.backend_class("needs_services").__name__ == "ServicesBackend"
        assert isinstance(sys.modules[module].SERVICES, ServerServices)
    finally:
        sys.modules.pop(module, None)


def test_unimportable_plugin_adapter_names_its_origin(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"broken": "qdash_missing_plugin_backend:Backend"}))

    assert isinstance(create_backend("qubex_emulator", {}), QubexEmulatorBackend)
    with pytest.raises(ImportError, match="'broken' could not be imported") as exc_info:
        create_backend("broken", {})

    assert FROM_MY_LAB in str(exc_info.value)


@pytest.mark.parametrize(
    ("attribute", "message"),
    [
        ("NotABackend", "is not a BaseBackend subclass"),
        ("Missing", "has no attribute 'Missing'"),
        ("make_wrong", "returned NotABackend, not a BaseBackend"),
    ],
)
def test_plugin_adapter_contract_errors_name_the_plugin(
    install_plugins: InstallPlugins, attribute: str, message: str
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:{attribute}"}))

    with pytest.raises(BackendRegistrationError, match=message) as exc_info:
        create_backend("plugin", {})

    assert FROM_MY_LAB in str(exc_info.value)


def test_backend_yaml_adapter_overrides_plugin(
    install_plugins: InstallPlugins, write_backend_yaml: WriteBackendYaml
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    write_backend_yaml({"plugin": {"adapter": f"{ADAPTERS}:make_custom"}})

    backend = create_backend("plugin", {})

    assert type(backend) is CustomBackend
    assert backend.config == {"from_factory": True}
    assert available_backends() == ("plugin", "qubex", "qubex_emulator")


def test_backend_yaml_entry_without_adapter_keeps_plugin(
    install_plugins: InstallPlugins, write_backend_yaml: WriteBackendYaml
) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:CustomBackend"}))
    write_backend_yaml({"plugin": {"options": {"nshots": 10}}})

    assert isinstance(create_backend("plugin", {}), CustomBackend)


def test_register_backend_overrides_plugin(install_plugins: InstallPlugins) -> None:
    install_plugins(("my-lab", {"plugin": f"{ADAPTERS}:MuxAwareBackend"}))
    sentinel = CustomBackend({"registered": True})
    register_backend("plugin", lambda config: sentinel)

    assert create_backend("plugin", {}) is sentinel


@pytest.mark.parametrize("name", ["qubex", "qubex_emulator"])
def test_second_plugin_cannot_claim_a_workspace_backend(
    install_plugins: InstallPlugins, name: str
) -> None:
    install_plugins(("rogue", {name: f"{ADAPTERS}:CustomBackend"}))

    with pytest.raises(BackendRegistrationError, match=f"{name!r} is claimed by") as exc_info:
        available_backends()

    assert f"plugin {name!r}" in str(exc_info.value)
    assert "plugin 'rogue'" in str(exc_info.value)


def test_two_plugins_cannot_claim_one_backend(install_plugins: InstallPlugins) -> None:
    install_plugins(
        ("lab-a", {"plugin": f"{ADAPTERS}:CustomBackend"}),
        ("lab-b", {"plugin": f"{ADAPTERS}:make_custom"}),
    )

    with pytest.raises(BackendRegistrationError, match="claimed by") as exc_info:
        create_backend("qubex_emulator", {})

    assert "plugin 'lab-a'" in str(exc_info.value)
    assert "plugin 'lab-b'" in str(exc_info.value)
