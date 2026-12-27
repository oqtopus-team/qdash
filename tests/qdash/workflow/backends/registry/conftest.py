"""Fixtures of the backend registry tests: an isolated registry, plugins.yaml, plugins."""

import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendSpec, BaseBackend, PluginSpec
from qdash.workflow.backends import registry
from tests.qdash.workflow.backends.registry._support import (
    ADAPTERS,
    AbstractCustomBackend,
    CustomBackend,
    ImportFailingBackend,
    InstallPlugins,
    MuxAwareBackend,
    NotABackend,
    WriteBackendYaml,
    make_custom,
    make_mux_aware,
    make_with_options,
    make_wrong,
)


@pytest.fixture
def install_plugins() -> InstallPlugins:
    """Register plugins, each given as ``(plugin_id, {backend: adapter})``."""

    def install(*plugins: tuple[str, Mapping[str, str]]) -> None:
        for plugin_id, backends in plugins:
            register_plugin(
                PluginSpec(
                    id=plugin_id,
                    name=plugin_id,
                    version="1",
                    sdk_api_version=PLUGIN_SDK_API_VERSION,
                    backends=tuple(
                        BackendSpec(name=name, adapter=adapter)
                        for name, adapter in backends.items()
                    ),
                )
            )

    return install


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Start each test with no registrations or ``plugins.yaml``, and only workspace plugins.

    The qubex and qubex_emulator backends come from the installed workspace plugins.
    """
    monkeypatch.setattr(registry, "_registered", {})
    clear_plugin_registry_cache()
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    adapters = ModuleType(ADAPTERS)
    for name, value in {
        "CustomBackend": CustomBackend,
        "AbstractCustomBackend": AbstractCustomBackend,
        "BaseBackend": BaseBackend,
        "NotABackend": NotABackend,
        "MuxAwareBackend": MuxAwareBackend,
        "ImportFailingBackend": ImportFailingBackend,
        "make_custom": make_custom,
        "make_mux_aware": make_mux_aware,
        "make_with_options": make_with_options,
        "make_wrong": make_wrong,
        "Namespace": SimpleNamespace(Backend=CustomBackend),
        "NOT_CALLABLE": "not callable",
    }.items():
        setattr(adapters, name, value)
    monkeypatch.setitem(sys.modules, ADAPTERS, adapters)
    yield
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


@pytest.fixture
def write_backend_yaml(tmp_path: Path) -> WriteBackendYaml:
    def write(backends: Mapping[str, Mapping[str, Any]]) -> None:
        path = tmp_path / "config" / "app" / "plugins.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"default_backend": "qubex", "backends": {k: dict(v) for k, v in backends.items()}}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    return write
