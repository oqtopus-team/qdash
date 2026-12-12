"""The task catalog lists plugin tasks from ``task_modules`` and ``qdash.plugins`` plugins.

Plugin sources are parsed statically, between the built-in tasks and the
``CALIB_TASKS_EXTRA_PATHS`` directories, as the workflow loader registers them.
"""

from __future__ import annotations

import importlib
import os
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest
from fastapi import HTTPException

from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.task_catalog import load_bundled_task_catalog
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache
from qdash.common.plugins import clear_plugin_registry_cache, register_plugin
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, PluginSpec, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from qdash.api.schemas.task_file import TaskInfo

PREFIX = "qdash_catalog_service_plugin"
# Top-level code a plugin may run on import; the catalog must never reach it.
IMPORT_TRAP = "import qibo\nraise RuntimeError('plugin code ran during catalog discovery')\n"


def task_source(class_name: str, description: str, *, prelude: str = "") -> str:
    return prelude + textwrap.dedent(
        f'''
        class {class_name}:
            """{description}"""

            name = "{class_name}"
            task_type = "qubit"
            run_parameters = {{"shots": RunParameterModel(default=256)}}
            output_parameters = {{"lab_frequency": None}}
        '''
    )


def builtin_names(backend: str) -> list[str]:
    return [str(task["name"]) for task in load_bundled_task_catalog()["backends"][backend]]


class PluginEnv:
    def __init__(self, root: Path, config_dir: Path) -> None:
        self.root = root
        self.config_dir = config_dir

    def module(self, dotted: str, source: str = "", *, package: bool = False) -> Path:
        parts = dotted.split(".")
        path = (
            self.root.joinpath(*parts, "__init__.py")
            if package
            else self.root.joinpath(*parts).with_suffix(".py")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        for depth in range(1, len(parts)):
            init = self.root.joinpath(*parts[:depth], "__init__.py")
            if not init.exists():
                init.write_text("", encoding="utf-8")
        path.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()
        return path

    def plugins_yaml(self, content: str) -> None:
        (self.config_dir / "plugins.yaml").write_text(textwrap.dedent(content), encoding="utf-8")
        clear_cache()

    @staticmethod
    def task_plugin(backend: str, *modules: str) -> None:
        """Register a plugin adding ``modules`` to the tasks of ``backend``."""
        register_plugin(
            PluginSpec(
                id=f"{backend.replace('_', '-')}-extra",
                name=f"{backend} extra tasks",
                version="1",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                tasks=(TaskSpec(backend=backend, modules=modules),),
            )
        )


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PluginEnv]:
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH", "CALIB_TASKS_EXTRA_PATHS"):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / "config"
    root = tmp_path / "site-packages"
    (config_dir / "app").mkdir(parents=True)
    root.mkdir()
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.syspath_prepend(str(root))
    env = PluginEnv(root, config_dir / "app")
    clear_plugin_registry_cache()
    env.plugins_yaml("backends: {}\n")
    yield env
    clear_plugin_registry_cache()
    clear_cache()


def tasks_by_name(service: TaskFileService, backend: str) -> dict[str, TaskInfo]:
    return {task.name: task for task in service.list_task_info(backend).tasks}


def test_task_modules_package_is_listed_with_its_metadata(plugin_env: PluginEnv) -> None:
    plugin_env.module(f"{PREFIX}.tasks", task_source("LabPackageInit", "Init."), package=True)
    plugin_env.module(f"{PREFIX}.tasks.sweep", task_source("LabSweep", "Sweep."))
    plugin_env.module(f"{PREFIX}.tasks.nested.probe", task_source("LabProbe", "Probe."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            tasks:
              lab: [LabSweep]
            task_modules:
              - {PREFIX}.tasks
        """
    )
    service = TaskFileService(extra_paths=[])

    tasks = tasks_by_name(service, "lab")

    assert set(tasks) == {"LabPackageInit", "LabSweep", "LabProbe"}
    sweep = tasks["LabSweep"]
    assert (sweep.task_type, sweep.description, sweep.file_path) == ("qubit", "Sweep.", "sweep.py")
    assert sweep.run_parameters == {"shots": {"value": 256}}
    assert sweep.output_parameters == ["lab_frequency"]
    assert (sweep.enabled, sweep.category) == (True, "lab")
    assert tasks["LabProbe"].file_path == "nested/probe.py"
    assert not tasks["LabProbe"].enabled
    assert "lab" in {backend.name for backend in service.list_backends().backends}
    assert service.task_names("lab") == ["LabProbe", "LabSweep", "LabPackageInit"]


def test_package_init_overrides_the_submodules_it_imports(plugin_env: PluginEnv) -> None:
    plugin_env.module(
        f"{PREFIX}.tasks", "from .sweep import *\n" + task_source("LabSweep", "Init."), package=True
    )
    plugin_env.module(f"{PREFIX}.tasks.sweep", task_source("LabSweep", "Submodule."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules: [{PREFIX}.tasks]
        """
    )

    tasks = TaskFileService(extra_paths=[]).list_task_info("lab").tasks

    assert [(task.name, task.description) for task in tasks] == [("LabSweep", "Init.")]


def test_single_task_module_is_parsed_without_running_plugin_code(plugin_env: PluginEnv) -> None:
    plugin_env.module(PREFIX, IMPORT_TRAP, package=True)
    plugin_env.module(f"{PREFIX}.other", task_source("NotListed", "Sibling."))
    plugin_env.module(f"{PREFIX}.single", task_source("LabSingle", "Single.", prelude=IMPORT_TRAP))
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules: [{PREFIX}.single]
        """
    )

    tasks = TaskFileService(extra_paths=[]).list_task_info("lab").tasks

    assert [(task.name, task.file_path) for task in tasks] == [("LabSingle", "single.py")]
    assert not [name for name in sys.modules if name.startswith(PREFIX)]
    assert "qibo" not in sys.modules


def test_task_spec_modules_are_listed(plugin_env: PluginEnv) -> None:
    plugin_env.module(
        f"{PREFIX}.entry", task_source("LabEntry", "Entry.", prelude=IMPORT_TRAP), package=True
    )
    plugin_env.task_plugin("lab", f"{PREFIX}.entry")
    service = TaskFileService(extra_paths=[])

    tasks = tasks_by_name(service, "lab")

    assert set(tasks) == {"LabEntry"}
    assert tasks["LabEntry"].file_path == "__init__.py"
    assert not tasks["LabEntry"].enabled
    assert "lab" in {backend.name for backend in service.list_backends().backends}
    assert not [name for name in sys.modules if name.startswith(PREFIX)]


def test_local_paths_win_over_task_specs_over_task_modules_over_built_ins(
    plugin_env: PluginEnv, tmp_path: Path
) -> None:
    builtin_order = TaskFileService(extra_paths=[]).task_names("qubex")
    plugin_env.module(
        f"{PREFIX}.configured",
        task_source("CheckRabi", "Module Rabi.")
        + task_source("CheckT1", "Module T1.")
        + task_source("LabOnly", "Module only."),
    )
    plugin_env.module(
        f"{PREFIX}.entry",
        task_source("CheckT1", "Entry T1.") + task_source("LabOnly", "Entry only."),
    )
    plugin_env.plugins_yaml(
        f"""
        backends:
          qubex:
            task_modules: [{PREFIX}.configured]
        """
    )
    plugin_env.task_plugin("qubex", f"{PREFIX}.entry")
    extra = tmp_path / "extra"
    (extra / "qubex").mkdir(parents=True)
    (extra / "qubex" / "local.py").write_text(task_source("LabOnly", "Local only."))

    service = TaskFileService(extra_paths=[extra])
    tasks = tasks_by_name(service, "qubex")

    assert tasks["CheckRabi"].description == "Module Rabi."
    assert tasks["CheckT1"].description == "Entry T1."
    assert tasks["LabOnly"].description == "Local only."
    assert set(tasks) == {*builtin_names("qubex"), "LabOnly"}
    assert service.task_names("qubex") == [*builtin_order, "LabOnly"]


def test_emulator_backend_borrows_a_qubex_plugin_task(plugin_env: PluginEnv) -> None:
    borrowed = next(
        name for name in builtin_names("qubex_emulator") if name in builtin_names("qubex")
    )
    plugin_env.module(f"{PREFIX}.qubex_tasks", task_source(borrowed, "Plugin qubex."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          qubex:
            tasks:
              all: [{borrowed}]
            task_modules: [{PREFIX}.qubex_tasks]
          qubex_emulator:
            tasks:
              all: [{borrowed}]
        """
    )

    service = TaskFileService(extra_paths=[])

    assert tasks_by_name(service, "qubex_emulator")[borrowed].description == "Plugin qubex."
    assert set(tasks_by_name(service, "qubex_emulator")) == set(builtin_names("qubex_emulator"))


def test_fake_plugin_task_wins_over_a_borrowed_qubex_plugin_task(plugin_env: PluginEnv) -> None:
    borrowed = next(
        name for name in builtin_names("qubex_emulator") if name in builtin_names("qubex")
    )
    plugin_env.module(f"{PREFIX}.qubex_tasks", task_source(borrowed, "Plugin qubex."))
    plugin_env.module(f"{PREFIX}.emulator_tasks", task_source(borrowed, "Plugin emulator."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          qubex:
            task_modules: [{PREFIX}.qubex_tasks]
          qubex_emulator:
            tasks:
              all: [{borrowed}]
            task_modules: [{PREFIX}.emulator_tasks]
        """
    )

    tasks = tasks_by_name(TaskFileService(extra_paths=[]), "qubex_emulator")

    assert tasks[borrowed].description == "Plugin emulator."


def test_a_custom_backend_borrows_the_tasks_of_the_backend_it_inherits_from(
    plugin_env: PluginEnv,
) -> None:
    plugin_env.module(f"{PREFIX}.hw_tasks", task_source("HwProbe", "Hardware probe."))
    plugin_env.module(f"{PREFIX}.sim_tasks", task_source("SimOnly", "Simulator only."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          my_hw:
            task_modules: [{PREFIX}.hw_tasks]
          my_sim:
            tasks:
              all: [HwProbe]
            task_modules: [{PREFIX}.sim_tasks]
        """
    )
    register_backend_manifest(BackendManifest(name="my_sim", inherits_tasks_from="my_hw"))
    try:
        tasks = tasks_by_name(TaskFileService(extra_paths=[]), "my_sim")
    finally:
        clear_backend_manifest_cache()

    assert tasks["HwProbe"].description == "Hardware probe."
    assert set(tasks) == {"HwProbe", "SimOnly"}
    assert set(tasks_by_name(TaskFileService(extra_paths=[]), "my_sim")) == {"SimOnly"}


def test_without_plugins_qubex_and_fake_match_the_built_in_catalog(plugin_env: PluginEnv) -> None:
    service = TaskFileService(extra_paths=[])

    assert set(tasks_by_name(service, "qubex")) == set(builtin_names("qubex"))
    # plugins.yaml lists no emulator task, so the emulator borrows every qubex task it lacks,
    # as the worker's task loader does.
    assert set(tasks_by_name(service, "qubex_emulator")) == set(
        builtin_names("qubex_emulator")
    ) | set(builtin_names("qubex"))


def test_unresolvable_plugin_degrades_without_breaking_other_backends(
    plugin_env: PluginEnv,
) -> None:
    plugin_env.plugins_yaml(
        f"""
        backends:
          qubex:
            task_modules: [{PREFIX}_absent]
          lab:
            task_modules: [{PREFIX}_absent, "not a module"]
        """
    )
    plugin_env.task_plugin("lab", f"{PREFIX}_gone")
    service = TaskFileService(extra_paths=[])

    assert set(tasks_by_name(service, "qubex")) == set(builtin_names("qubex"))
    assert "lab" not in {backend.name for backend in service.list_backends().backends}
    with pytest.raises(HTTPException) as exc_info:
        service.list_task_info("lab")
    assert exc_info.value.status_code == 404


def test_changed_plugin_source_refreshes_the_cached_list(plugin_env: PluginEnv) -> None:
    path = plugin_env.module(f"{PREFIX}.tasks", task_source("LabSweep", "Before."))
    plugin_env.plugins_yaml(
        f"""
        backends:
          lab:
            task_modules: [{PREFIX}.tasks]
        """
    )
    service = TaskFileService(extra_paths=[])
    assert tasks_by_name(service, "lab")["LabSweep"].description == "Before."

    path.write_text(task_source("LabSweep", "After."), encoding="utf-8")
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 10))

    assert tasks_by_name(service, "lab")["LabSweep"].description == "After."
