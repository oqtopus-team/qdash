"""QDash finds the plugin through its entry points and ``plugins.yaml``."""

from __future__ import annotations

import textwrap
import tomllib
from importlib.metadata import EntryPoints
from pathlib import Path

import pytest

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.task_catalog import plugins
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import BaseTask
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.registry import available_backends, backend_class
from qdash.workflow.calibtasks import loader
from qdash_qibocal_emulator.backend import QibocalEmulatorBackend
from qdash_qibocal_emulator.plugin import PLUGIN

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = PLUGIN_ROOT / "src" / "qdash_qibocal_emulator" / "tasks"
TASK_NAMES = {"CheckResonatorSpectroscopy", "CheckQubitSpectroscopy", "CheckRabi", "CheckT1"}


@pytest.fixture
def qibocal_emulator_deployment(tmp_path, monkeypatch):
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: qubex
            backends:
              qibocal_emulator:
                description: "Qibocal emulator (experimental)"
                adapter: "qdash_qibocal_emulator.backend:QibocalEmulatorBackend"
                task_modules:
                  - qdash_qibocal_emulator.tasks
                options:
                  platform: dummy
                  nshots: 256
                tasks:
                  One Qubit:
                    - CheckResonatorSpectroscopy
                    - CheckQubitSpectroscopy
                    - CheckRabi
                    - CheckT1
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(loader, "_loaded_backends", set())
    clear_cache()
    yield
    clear_cache()


@pytest.mark.usefixtures("qibocal_emulator_deployment")
def test_the_adapter_builds_the_backend():
    assert "qibocal_emulator" in available_backends()
    assert backend_class("qibocal_emulator") is QibocalEmulatorBackend
    backend = create_backend("qibocal_emulator", {"chip_id": "emu"})
    assert isinstance(backend, QibocalEmulatorBackend)
    # QDash merges the deployment's options into backend_options; the plugin reads only those.
    assert backend.options.platform == "dummy"
    assert backend.options.nshots == 256
    assert not backend.is_connected


@pytest.mark.usefixtures("qibocal_emulator_deployment")
def test_run_backend_options_override_the_deployment_options():
    backend = create_backend(
        "qibocal_emulator", {"chip_id": "emu", "backend_options": {"nshots": 64}}
    )
    assert isinstance(backend, QibocalEmulatorBackend)
    assert backend.options.platform == "dummy"
    assert backend.options.nshots == 64


@pytest.mark.usefixtures("qibocal_emulator_deployment")
def test_the_task_loader_registers_the_task_module():
    loader.ensure_backend_tasks_loaded("qibocal_emulator")
    assert set(BaseTask.registry["qibocal_emulator"]) >= TASK_NAMES


@pytest.mark.usefixtures("qibocal_emulator_deployment")
def test_the_catalog_finds_the_task_module_without_importing_it():
    sources = plugins.plugin_task_sources("qibocal_emulator")
    # An installed plugin also declares the module as its own; both name the same package.
    assert sources
    assert {(source.module, source.directory) for source in sources} == {
        ("qdash_qibocal_emulator.tasks", TASKS_DIR)
    }
    assert "qibocal_emulator" in plugins.plugin_backends()


def test_the_api_treats_the_backend_as_database_only():
    manifest = get_backend_manifest("qibocal_emulator")
    assert manifest.config_tree is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.wiring_path("emu") is None


def test_the_package_declares_only_the_plugin_entry_point():
    pyproject = tomllib.loads((PLUGIN_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["entry-points"] == {
        "qdash.plugins": {"qibocal_emulator": "qdash_qibocal_emulator.plugin:PLUGIN"}
    }


def test_the_plugin_spec_contributes_the_backend_and_its_tasks():
    [backend] = PLUGIN.backends
    assert PLUGIN.id == "qibocal_emulator"
    # The spec pins the literal contract version once; the backend inherits it.
    assert PLUGIN.sdk_api_version == "1.0.0"
    assert QibocalEmulatorBackend.sdk_api_version is None
    assert backend.name == "qibocal_emulator"
    assert backend.adapter == "qdash_qibocal_emulator.backend:QibocalEmulatorBackend"
    assert backend.manifest is None
    assert backend.task_modules == ("qdash_qibocal_emulator.tasks",)


def test_the_plugin_builds_the_backend_without_an_adapter(tmp_path, monkeypatch):
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: qibocal_emulator
            backends:
              qibocal_emulator:
                options:
                  platform: dummy
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    register_plugin(PLUGIN)
    clear_cache()
    try:
        assert "qibocal_emulator" in available_backends()
        assert backend_class("qibocal_emulator") is QibocalEmulatorBackend
        backend = create_backend("qibocal_emulator", {"backend_options": {"platform": "dummy"}})
        assert isinstance(backend, QibocalEmulatorBackend)
        assert backend.options.platform == "dummy"
    finally:
        clear_plugin_registry_cache()
        clear_cache()
