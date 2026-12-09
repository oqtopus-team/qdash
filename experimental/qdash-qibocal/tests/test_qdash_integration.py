"""QDash finds the plugin through ``backend.yaml``, as a deployment enables it."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from qdash.api.lib.backend_capabilities import get_backend_capabilities
from qdash.api.lib.task_catalog import plugins
from qdash.common.config.backend import clear_cache
from qdash.common.config.loader import ConfigLoader
from qdash.workflow.backends.factory import create_backend
from qdash.workflow.backends.registry import available_backends, backend_class
from qdash.workflow.calibtasks import loader
from qdash.workflow.calibtasks.base import BaseTask
from qdash_qibocal.backend import QibocalBackend

TASKS_DIR = Path(__file__).resolve().parents[1] / "src" / "qdash_qibocal" / "tasks"
TASK_NAMES = {"CheckResonatorSpectroscopy", "CheckQubitSpectroscopy", "CheckRabi", "CheckT1"}


@pytest.fixture
def qibocal_deployment(tmp_path, monkeypatch):
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    (app / "backend.yaml").write_text(
        textwrap.dedent(
            """
            default_backend: qubex
            backends:
              qibocal:
                description: "Qibocal emulator (experimental)"
                adapter: "qdash_qibocal.backend:QibocalBackend"
                task_modules:
                  - qdash_qibocal.tasks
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


@pytest.mark.usefixtures("qibocal_deployment")
def test_the_adapter_builds_the_backend():
    assert "qibocal" in available_backends()
    assert backend_class("qibocal") is QibocalBackend
    backend = create_backend("qibocal", {"chip_id": "emu"})
    assert isinstance(backend, QibocalBackend)
    # QDash merges the deployment's options into backend_options; the plugin reads only those.
    assert backend.options.platform == "dummy"
    assert backend.options.nshots == 256
    assert not backend.is_connected


@pytest.mark.usefixtures("qibocal_deployment")
def test_run_backend_options_override_the_deployment_options():
    backend = create_backend("qibocal", {"chip_id": "emu", "backend_options": {"nshots": 64}})
    assert isinstance(backend, QibocalBackend)
    assert backend.options.platform == "dummy"
    assert backend.options.nshots == 64


@pytest.mark.usefixtures("qibocal_deployment")
def test_the_task_loader_registers_the_task_module():
    loader.ensure_backend_tasks_loaded("qibocal")
    assert set(BaseTask.registry["qibocal"]) >= TASK_NAMES


@pytest.mark.usefixtures("qibocal_deployment")
def test_the_catalog_finds_the_task_module_without_importing_it():
    sources = plugins.plugin_task_sources("qibocal")
    # An installed plugin also adds its entry point; both name the same package.
    assert sources
    assert {(source.module, source.directory) for source in sources} == {
        ("qdash_qibocal.tasks", TASKS_DIR)
    }
    assert "qibocal" in plugins.plugin_backends()


def test_the_api_treats_the_backend_as_database_only():
    capabilities = get_backend_capabilities("qibocal")
    assert not capabilities.config_tree
    assert not capabilities.parameter_yaml_sync
    assert capabilities.wiring_path("emu") is None
