"""The API lists the Qblox tasks from the declared catalog, without importing Qblox software."""

from __future__ import annotations

from typing import TYPE_CHECKING

from isolation import imported_modules

from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash_qblox.plugin import PLUGIN

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

[BACKEND] = PLUGIN.backends
CATALOG = "qdash_qblox.tasks:TASK_CATALOG"

# In bring-up order, as tasks.registry lists them.
TASK_ORDER = [
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckT1",
    "CheckRamsey",
]


def listed() -> dict[str, TaskInfo]:
    clear_declared_catalog_cache()
    with isolated_task_registry("qdash_qblox.tasks"):
        tasks = declared_catalog_tasks(
            PluginTaskCatalog(BACKEND.name, CATALOG, TASK_CATALOG_SOURCE)
        )
    assert tasks is not None
    return {task.name: task for task in tasks}


def test_the_backend_declares_its_task_catalog() -> None:
    assert BACKEND.task_modules == ("qdash_qblox.tasks",)
    assert BACKEND.task_catalog == CATALOG


def test_catalog_lists_every_task_in_bring_up_order() -> None:
    tasks = listed()
    assert list(tasks) == TASK_ORDER
    for task in tasks.values():
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.output_parameters
    detuning = tasks["CheckResonatorSpectroscopy"].run_parameters["detuning_range"]
    assert detuning["unit"] == "Hz"
    assert detuning["value_type"] == "np.linspace"
    assert detuning["value"] == [-4_000_000.0, 4_000_000.0, 161]
    assert tasks["CheckT1"].file_path == "one_qubit_coarse/check_t1.py"


def test_listing_the_catalog_imports_no_qblox_software() -> None:
    modules = imported_modules(
        f"""
        from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
        from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
        tasks = declared_catalog_tasks(
            PluginTaskCatalog("qblox", {CATALOG!r}, TASK_CATALOG_SOURCE)
        )
        assert tasks is not None and len(tasks) == {len(TASK_ORDER)}, tasks
        """
    )
    assert not modules & {"qblox_scheduler", "qblox_instruments", "qcodes"}
