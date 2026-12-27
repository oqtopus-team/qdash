"""The API lists the Tergite tasks from the declared catalog, without importing Tergite Tuner."""

from __future__ import annotations

from typing import TYPE_CHECKING

from isolation import imported_modules

from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash_tergite_emulator.plugin import PLUGIN

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

[BACKEND] = PLUGIN.backends
CATALOG = "qdash_tergite_emulator.tasks:TASK_CATALOG"
FULL_INPUTS = ["readout_frequency", "qubit_frequency", "pi_amplitude", "pi_duration"]

# In bring-up order, as tasks.registry lists them.
TASK_ORDER = [
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckRamsey",
    "CheckT1",
]


def listed() -> dict[str, TaskInfo]:
    clear_declared_catalog_cache()
    with isolated_task_registry("qdash_tergite_emulator.tasks"):
        tasks = declared_catalog_tasks(
            PluginTaskCatalog(BACKEND.name, CATALOG, TASK_CATALOG_SOURCE)
        )
    assert tasks is not None
    return {task.name: task for task in tasks}


def test_the_backend_declares_its_task_catalog() -> None:
    assert BACKEND.task_modules == ("qdash_tergite_emulator.tasks",)
    assert BACKEND.task_catalog == CATALOG


def test_catalog_lists_the_five_tasks_in_bring_up_order() -> None:
    tasks = listed()
    assert list(tasks) == TASK_ORDER
    for task in tasks.values():
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.run_parameters == {}

    assert tasks["CheckResonatorSpectroscopy"].input_parameters == {}
    assert tasks["CheckResonatorSpectroscopy"].output_parameters == ["readout_frequency"]
    assert list(tasks["CheckQubitSpectroscopy"].input_parameters) == ["readout_frequency"]
    assert tasks["CheckQubitSpectroscopy"].output_parameters == ["qubit_frequency"]
    assert list(tasks["CheckRabi"].input_parameters) == ["readout_frequency", "qubit_frequency"]
    assert tasks["CheckRabi"].output_parameters == ["pi_amplitude", "pi_duration"]
    assert list(tasks["CheckRamsey"].input_parameters) == FULL_INPUTS
    assert tasks["CheckRamsey"].output_parameters == ["qubit_frequency"]
    assert list(tasks["CheckT1"].input_parameters) == FULL_INPUTS
    assert tasks["CheckT1"].output_parameters == ["t1"]
    assert tasks["CheckT1"].file_path == "one_qubit_coarse/check_t1.py"


def test_catalog_lists_parameter_units() -> None:
    tasks = listed()
    readout = tasks["CheckQubitSpectroscopy"].input_parameters["readout_frequency"]
    assert readout["unit"] == "GHz"
    assert readout["resolution"] == "database_required"
    assert readout["description"] == "Readout frequency"
    assert tasks["CheckT1"].input_parameters["pi_duration"]["unit"] == "ns"
    assert tasks["CheckT1"].input_parameters["pi_amplitude"]["unit"] == "a.u."


def test_listing_the_catalog_imports_no_emulator_software() -> None:
    modules = imported_modules(
        f"""
        from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
        from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
        tasks = declared_catalog_tasks(
            PluginTaskCatalog("tergite_emulator", {CATALOG!r}, TASK_CATALOG_SOURCE)
        )
        assert tasks is not None and len(tasks) == {len(TASK_ORDER)}, tasks
        """
    )
    assert not modules & {"tergite_tuner", "xarray", "quantify_scheduler"}
