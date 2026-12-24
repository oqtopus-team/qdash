"""The API lists the Qibocal tasks from the declared catalog, without importing Qibocal."""

from __future__ import annotations

from typing import TYPE_CHECKING

from isolation import imported_modules

from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash_qibocal_emulator.plugin import PLUGIN

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

[BACKEND] = PLUGIN.backends
CATALOG = "qdash_qibocal_emulator.tasks:TASK_CATALOG"

# In bring-up order, as tasks.registry lists them.
TASK_ORDER = [
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckT1",
]


def listed() -> dict[str, TaskInfo]:
    clear_declared_catalog_cache()
    with isolated_task_registry("qdash_qibocal_emulator.tasks"):
        tasks = declared_catalog_tasks(
            PluginTaskCatalog(BACKEND.name, CATALOG, TASK_CATALOG_SOURCE)
        )
    assert tasks is not None
    return {task.name: task for task in tasks}


def test_the_backend_declares_its_task_catalog() -> None:
    assert BACKEND.task_modules == ("qdash_qibocal_emulator.tasks",)
    assert BACKEND.task_catalog == CATALOG


def test_catalog_lists_the_four_tasks_in_bring_up_order() -> None:
    tasks = listed()
    assert list(tasks) == TASK_ORDER
    for task in tasks.values():
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description

    assert tasks["CheckResonatorSpectroscopy"].input_parameters == {}
    assert tasks["CheckResonatorSpectroscopy"].output_parameters == ["readout_frequency"]
    assert tasks["CheckQubitSpectroscopy"].output_parameters == ["qubit_frequency"]
    assert tasks["CheckRabi"].output_parameters == ["pi_amplitude", "pi_duration"]
    assert tasks["CheckT1"].output_parameters == ["t1"]
    assert list(tasks["CheckT1"].input_parameters) == [
        "qubit_frequency",
        "readout_frequency",
        "pi_amplitude",
        "pi_duration",
    ]
    assert tasks["CheckT1"].file_path == "one_qubit_coarse/check_t1.py"


def test_catalog_lists_parameter_units_and_defaults() -> None:
    tasks = listed()
    readout = tasks["CheckQubitSpectroscopy"].input_parameters["readout_frequency"]
    assert readout["unit"] == "GHz"
    assert readout["resolution"] == "database_required"
    assert readout["description"] == "Readout frequency"

    pi_duration = tasks["CheckT1"].input_parameters["pi_duration"]
    assert pi_duration["unit"] == "ns"

    run = tasks["CheckResonatorSpectroscopy"].run_parameters
    assert run["frequency_range"]["unit"] == "GHz"
    assert run["frequency_range"]["value_type"] == "np.arange"
    assert run["frequency_width"]["unit"] == "MHz"
    assert run["readout_amplitude"]["value"] == 0.1

    delay = tasks["CheckT1"].run_parameters["delay_range"]
    assert delay["unit"] == "ns"
    assert delay["value"] == [16, 200_000, 4_000]


def test_listing_the_catalog_imports_no_emulator_software() -> None:
    modules = imported_modules(
        f"""
        from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
        from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
        tasks = declared_catalog_tasks(
            PluginTaskCatalog("qibocal_emulator", {CATALOG!r}, TASK_CATALOG_SOURCE)
        )
        assert tasks is not None and len(tasks) == {len(TASK_ORDER)}, tasks
        """
    )
    assert not modules & {"qibocal", "qibolab", "qibo"}
