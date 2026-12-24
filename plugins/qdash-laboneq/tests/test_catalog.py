"""The API lists the LabOne Q tasks from the declared catalog, without importing laboneq."""

from __future__ import annotations

from typing import TYPE_CHECKING

from isolation import imported_modules

from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash_laboneq.plugin import PLUGIN

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

[BACKEND] = PLUGIN.backends
CATALOG = "qdash_laboneq.tasks:TASK_CATALOG"

# In bring-up order, as tasks.registry lists them. Outputs carry the Qubex names and units,
# so results from either backend share metrics.
OUTPUTS = {
    "CheckResonatorSpectroscopy": ["readout_frequency"],
    "CheckQubitSpectroscopy": ["qubit_frequency"],
    "CheckRabi": ["pi_amplitude", "hpi_amplitude", "rabi_amplitude"],
    "CheckT1": ["t1"],
    "CheckRamsey": ["t2_star", "ramsey_frequency", "qubit_frequency"],
}
INPUTS = {
    "CheckResonatorSpectroscopy": [],
    "CheckQubitSpectroscopy": ["readout_frequency"],
    "CheckRabi": ["qubit_frequency", "readout_frequency"],
    "CheckT1": ["qubit_frequency", "readout_frequency", "pi_amplitude"],
    "CheckRamsey": ["qubit_frequency", "readout_frequency", "hpi_amplitude"],
}


def listed() -> dict[str, TaskInfo]:
    clear_declared_catalog_cache()
    with isolated_task_registry("qdash_laboneq.tasks"):
        tasks = declared_catalog_tasks(
            PluginTaskCatalog(BACKEND.name, CATALOG, TASK_CATALOG_SOURCE)
        )
    assert tasks is not None
    return {task.name: task for task in tasks}


def test_the_backend_declares_its_task_catalog() -> None:
    assert BACKEND.task_modules == ("qdash_laboneq.tasks",)
    assert BACKEND.task_catalog == CATALOG


def test_catalog_lists_every_task_in_bring_up_order() -> None:
    tasks = listed()
    assert list(tasks) == list(OUTPUTS)
    for name, task in tasks.items():
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.output_parameters == OUTPUTS[name]
        assert list(task.input_parameters) == INPUTS[name]
        for spec in task.input_parameters.values():
            assert spec["resolution"] == "database_optional"
    assert tasks["CheckT1"].input_parameters["qubit_frequency"]["unit"] == "GHz"
    assert tasks["CheckT1"].file_path == "one_qubit_coarse/check_t1.py"


def test_catalog_lists_run_parameters_and_units() -> None:
    tasks = listed()
    detuning = tasks["CheckResonatorSpectroscopy"].run_parameters["detuning_range"]
    assert detuning["unit"] == "Hz"
    assert detuning["value_type"] == "np.arange"
    assert detuning["value"] == [-5_000_000, 5_000_000, 100_000]
    delay = tasks["CheckT1"].run_parameters["delay_range"]
    assert (delay["unit"], delay["value_type"], delay["value"]) == (
        "ns",
        "np.linspace",
        [0, 120_000, 61],
    )
    assert tasks["CheckRabi"].run_parameters["amplitude_range"]["value"] == [0.0, 1.0, 41]
    assert tasks["CheckRamsey"].run_parameters["detuning"]["unit"] == "Hz"
    assert tasks["CheckRamsey"].run_parameters["count"]["value"] == 1024


def test_listing_the_catalog_imports_no_control_software() -> None:
    modules = imported_modules(
        f"""
        from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
        from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
        tasks = declared_catalog_tasks(
            PluginTaskCatalog("laboneq", {CATALOG!r}, TASK_CATALOG_SOURCE)
        )
        assert tasks is not None and len(tasks) == {len(OUTPUTS)}, tasks
        """
    )
    assert not modules & {"laboneq", "laboneq_applications", "zhinst"}
