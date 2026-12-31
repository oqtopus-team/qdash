"""The backend registry refuses backends built against an incompatible plugin SDK contract."""

from __future__ import annotations

from importlib.metadata import EntryPoints
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.mux_mapping import MuxMapping
from qdash.common.plugins import clear_plugin_registry_cache
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BaseBackend,
    ExecutionConfigProtocol,
    MuxMappingProtocol,
    PluginCompatibilityError,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible, parse_semver
from qdash.workflow.backends import registry
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.registry import (
    BackendRegistrationError,
    backend_class,
    register_backend,
)
from qdash.workflow.execution.config import ExecutionConfig
from qdash_qubex import plugin as qubex_plugin
from qdash_qubex.backend import QubexBackend
from qdash_qubex_emulator import plugin as emulator_plugin
from qdash_qubex_emulator.backend import QubexEmulatorBackend

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path
    from types import ModuleType


def _bumped(*, major: int = 0, minor: int = 0, patch: int = 0) -> str:
    """``PLUGIN_SDK_API_VERSION`` with each part raised by the given amount."""
    cur_major, cur_minor, cur_patch = parse_semver(PLUGIN_SDK_API_VERSION)
    return f"{cur_major + major}.{cur_minor + minor}.{cur_patch + patch}"


INCOMPATIBLE = [
    pytest.param(_bumped(major=1), id="newer-major"),
    pytest.param(_bumped(minor=1), id="newer-minor"),
    pytest.param(_bumped(patch=1), id="newer-patch"),
]
COMPATIBLE = [pytest.param(None, id="unpinned"), pytest.param(PLUGIN_SDK_API_VERSION, id="current")]


class _LabBackend(BaseBackend):
    name = "lab"

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.config = config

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
        return "lab-1"

    def get_instance(self) -> object:
        return object()


def _backend_pinned_to(version: str | None) -> type[_LabBackend]:
    class _Pinned(_LabBackend):
        sdk_api_version: ClassVar[str | None] = version

    return _Pinned


def _factory_of(backend_cls: type[_LabBackend]) -> registry.BackendFactory:
    """A factory callable, not a class, that builds ``backend_cls``."""

    def build(config: Mapping[str, Any]) -> BaseBackend:
        return backend_cls(config)

    return build


def _assert_incompatible(err: BackendRegistrationError, version: str) -> None:
    assert isinstance(err.__cause__, PluginCompatibilityError)
    assert version in str(err)
    assert PLUGIN_SDK_API_VERSION in str(err)
    assert "'lab" in str(err)


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Start with no registrations, plugins, or ``plugins.yaml``."""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    yield
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


@pytest.mark.parametrize(
    ("backend_cls", "plugin_module"),
    [(QubexBackend, qubex_plugin), (QubexEmulatorBackend, emulator_plugin)],
)
def test_workspace_plugins_declare_a_compatible_sdk_api_version_once(
    backend_cls: type[BaseBackend], plugin_module: ModuleType
) -> None:
    # The spec pins the contract it was built against as a literal, so a later compatible
    # SDK release keeps loading it unchanged; its backend and manifest inherit the version.
    # Both resolve the Qubex configuration tree through ``resolve_plugin_data_dir`` (contract
    # 1.4.0) and bound the Qubex batch runners with ``BatchSpec`` and ``BatchCapability``
    # (contract 1.5.0).
    required = plugin_module.REQUIRED_SDK_API_VERSION
    assert plugin_module.PLUGIN.sdk_api_version == required == "1.5.0"
    assert is_sdk_api_compatible(required, current=PLUGIN_SDK_API_VERSION)
    assert backend_cls.sdk_api_version is None
    [backend] = plugin_module.PLUGIN.backends
    assert backend.manifest is not None
    assert backend.manifest.sdk_api_version is None


@pytest.mark.parametrize("version", INCOMPATIBLE)
def test_backend_class_with_an_incompatible_version_is_rejected(version: str) -> None:
    with pytest.raises(BackendRegistrationError) as info:
        register_backend("lab", _backend_pinned_to(version))

    _assert_incompatible(info.value, version)
    assert "lab" not in registry._registered


@pytest.mark.parametrize("version", INCOMPATIBLE)
def test_class_loaded_from_a_source_with_an_incompatible_version_is_rejected(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    # A source registered before the check, as a plugin or plugins.yaml adapter is.
    monkeypatch.setitem(registry._registered, "lab", _backend_pinned_to(version))

    with pytest.raises(BackendRegistrationError) as info:
        backend_class("lab")
    with pytest.raises(BackendRegistrationError):
        create_backend("lab", {})

    assert isinstance(info.value.__cause__, BackendRegistrationError)
    _assert_incompatible(info.value.__cause__, version)


@pytest.mark.parametrize("version", INCOMPATIBLE)
def test_factory_returning_an_incompatible_backend_is_rejected(version: str) -> None:
    pinned = _backend_pinned_to(version)
    register_backend("lab", _factory_of(pinned))

    with pytest.raises(BackendRegistrationError) as info:
        create_backend("lab", {})

    _assert_incompatible(info.value, version)


@pytest.mark.parametrize("version", COMPATIBLE)
def test_compatible_or_unpinned_backend_class_is_built(version: str | None) -> None:
    pinned = _backend_pinned_to(version)
    register_backend("lab", pinned)

    assert backend_class("lab") is pinned
    assert isinstance(create_backend("lab", {"chip_id": "chip-1"}), pinned)


@pytest.mark.parametrize("version", COMPATIBLE)
def test_factory_returning_a_compatible_or_unpinned_backend_is_built(
    version: str | None,
) -> None:
    pinned = _backend_pinned_to(version)
    register_backend("lab", _factory_of(pinned))

    assert isinstance(create_backend("lab", {}), pinned)


def test_server_objects_satisfy_the_hook_protocols() -> None:
    mapping: MuxMappingProtocol = MuxMapping.from_groups({0: ["0", "1"]})
    config: ExecutionConfigProtocol = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        backend_name="lab",
        project_id="project-1",
    )

    assert list(mapping.mux_ids) == [0]
    assert mapping.qids_of(0) == ("0", "1")
    assert config.chip_id == "chip-1"
    assert config.calib_data_path
