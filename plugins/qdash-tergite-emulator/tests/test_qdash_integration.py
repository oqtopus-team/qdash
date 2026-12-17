"""QDash finds the plugin, its manifest, and its flow template through its entry points and
``plugins.yaml``."""

from __future__ import annotations

import textwrap
import tomllib
from importlib.metadata import EntryPoints
from pathlib import Path

import pytest

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.lib.task_catalog import plugins
from qdash.api.services.flow.templates import TemplateCatalog
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.common.plugins import registry as plugin_registry
from qdash.plugin_sdk import BaseTask
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.registry import available_backends, backend_class
from qdash.workflow.calibtasks import loader
from qdash_tergite_emulator.backend import TergiteEmulatorBackend
from qdash_tergite_emulator.manifest import FLOW_TEMPLATES_DIR, MANIFEST
from qdash_tergite_emulator.plugin import PLUGIN

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = PLUGIN_ROOT / "src" / "qdash_tergite_emulator" / "tasks"
TASK_NAMES = {
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckT1",
}


@pytest.fixture
def tergite_emulator_deployment(tmp_path, monkeypatch):
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: qubex
            backends:
              tergite_emulator:
                description: "Tergite Tuner dummy mode (experimental)"
                adapter: "qdash_tergite_emulator.backend:TergiteEmulatorBackend"
                task_modules:
                  - qdash_tergite_emulator.tasks
                options:
                  cluster_mode: dummy
                  save_plot: false
                  qubit_map:
                    "0": q16
                tasks:
                  One Qubit:
                    - CheckResonatorSpectroscopy
                    - CheckQubitSpectroscopy
                    - CheckRabi
                    - CheckRamsey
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


@pytest.mark.usefixtures("tergite_emulator_deployment")
def test_the_adapter_builds_the_backend():
    assert "tergite_emulator" in available_backends()
    assert backend_class("tergite_emulator") is TergiteEmulatorBackend
    backend = create_backend("tergite_emulator", {"chip_id": "emu"})
    assert isinstance(backend, TergiteEmulatorBackend)
    # QDash merges the deployment's options into backend_options; the plugin reads only those.
    assert backend.options.save_plot is False
    assert backend.resolve_qubit("0") == "q16"
    assert not backend.is_connected


@pytest.mark.usefixtures("tergite_emulator_deployment")
def test_run_backend_options_override_the_deployment_options():
    backend = create_backend(
        "tergite_emulator",
        {"chip_id": "emu", "backend_options": {"save_plot": True, "keep_data_files": True}},
    )
    assert isinstance(backend, TergiteEmulatorBackend)
    assert backend.options.save_plot is True
    assert backend.options.keep_data_files is True
    assert backend.resolve_qubit("0") == "q16"


@pytest.mark.usefixtures("tergite_emulator_deployment")
def test_a_run_cannot_switch_to_real_hardware():
    with pytest.raises(ValueError, match="cluster_mode must be 'dummy'"):
        create_backend(
            "tergite_emulator", {"chip_id": "emu", "backend_options": {"cluster_mode": "real"}}
        )


@pytest.mark.usefixtures("tergite_emulator_deployment")
def test_the_task_loader_registers_the_task_module():
    loader.ensure_backend_tasks_loaded("tergite_emulator")
    assert set(BaseTask.registry["tergite_emulator"]) >= TASK_NAMES


@pytest.mark.usefixtures("tergite_emulator_deployment")
def test_the_catalog_finds_the_task_module_without_importing_it():
    sources = plugins.plugin_task_sources("tergite_emulator")
    # An installed plugin also declares the module as its own; both name the same package.
    assert sources
    assert {(source.module, source.directory) for source in sources} == {
        ("qdash_tergite_emulator.tasks", TASKS_DIR)
    }
    assert "tergite_emulator" in plugins.plugin_backends()


@pytest.fixture
def registered_plugin(tmp_path, monkeypatch):
    """Register only this plugin's spec, as an installed entry point would."""
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        "default_backend: tergite_emulator\nbackends:\n  tergite_emulator: {}\n", encoding="utf-8"
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(plugin_registry, "entry_points", lambda *, group: EntryPoints(()))
    clear_plugin_registry_cache()
    register_plugin(PLUGIN)
    clear_cache()
    yield
    clear_plugin_registry_cache()
    clear_cache()


@pytest.mark.usefixtures("registered_plugin")
def test_the_api_reads_the_manifest_and_treats_the_backend_as_database_only():
    manifest = get_backend_manifest("tergite_emulator")
    assert manifest is MANIFEST
    assert manifest.config_tree is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.wiring_path("emu") is None


@pytest.mark.usefixtures("registered_plugin")
def test_the_workflow_editor_lists_and_reads_the_flow_template(tmp_path):
    # An empty core index isolates the listing from QDash's own templates.
    core = tmp_path / "core-templates"
    core.mkdir()
    (core / "templates.json").write_text("[]", encoding="utf-8")
    catalog = TemplateCatalog(core, include_plugin_templates=True)

    [template] = catalog.list_templates(backend="tergite_emulator")
    assert template.model_dump() == {
        "id": "tergite_emulator_calibration",
        "name": "Tergite Emulator Calibration",
        "description": template.description,
        "category": "testing",
        "backend": "tergite_emulator",
        "filename": "tergite_emulator.py",
        "function_name": "tergite_emulator_calibration",
    }
    assert template.description

    with_code = catalog.get_template("tergite_emulator_calibration")
    assert with_code.code == (FLOW_TEMPLATES_DIR / "tergite_emulator.py").read_text(
        encoding="utf-8"
    )
    assert "def tergite_emulator_calibration(" in with_code.code


def test_the_package_declares_only_the_plugin_entry_point():
    pyproject = tomllib.loads((PLUGIN_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["entry-points"] == {
        "qdash.plugins": {"tergite_emulator": "qdash_tergite_emulator.plugin:PLUGIN"}
    }


def test_tergite_tuner_is_an_optional_backend_extra():
    project = tomllib.loads((PLUGIN_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["requires-python"] == ">=3.11"
    assert not any(dep.startswith("tergite") for dep in project["dependencies"])
    assert project["optional-dependencies"] == {"backend": ["tergite-tuner>=2026.10.0,<2027"]}


def test_the_plugin_spec_contributes_the_backend_and_its_tasks():
    [backend] = PLUGIN.backends
    assert PLUGIN.id == "tergite_emulator"
    # The spec pins the literal contract version once; the backend inherits it.
    assert PLUGIN.sdk_api_version == "1.1.0"
    assert TergiteEmulatorBackend.sdk_api_version is None
    assert backend.name == "tergite_emulator"
    assert backend.adapter == "qdash_tergite_emulator.backend:TergiteEmulatorBackend"
    assert backend.manifest is MANIFEST
    assert backend.task_modules == ("qdash_tergite_emulator.tasks",)


def test_the_plugin_builds_the_backend_without_an_adapter(tmp_path, monkeypatch):
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "plugins.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: tergite_emulator
            backends:
              tergite_emulator:
                options:
                  keep_data_files: true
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
        assert "tergite_emulator" in available_backends()
        assert backend_class("tergite_emulator") is TergiteEmulatorBackend
        backend = create_backend("tergite_emulator", {"backend_options": {"save_plot": False}})
        assert isinstance(backend, TergiteEmulatorBackend)
        assert backend.options.keep_data_files is True
        assert backend.options.save_plot is False
    finally:
        clear_plugin_registry_cache()
        clear_cache()
