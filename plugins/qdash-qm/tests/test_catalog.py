"""The API lists the QM tasks from the declared catalog, without importing qm-qua or QuAM."""

from __future__ import annotations

from typing import TYPE_CHECKING

from isolation import imported_modules

from qdash.api.lib.task_catalog.declared import (
    clear_declared_catalog_cache,
    declared_catalog_tasks,
)
from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
from qdash.plugin_sdk.testing import isolated_task_registry
from qdash_qm.plugin import PLUGIN

if TYPE_CHECKING:
    from qdash.api.schemas.task_file import TaskInfo

[BACKEND] = PLUGIN.backends
CATALOG = "qdash_qm.tasks:TASK_CATALOG"

# In bring-up order, as tasks.registry lists them.
TASK_ORDER = [
    "CheckResonatorSpectroscopy",
    "CheckQubitSpectroscopy",
    "CheckRabi",
    "CheckT1",
    "CheckRamsey",
    "CheckT2Echo",
    "ReadoutClassification",
]
FILE_PATHS = {
    "CheckResonatorSpectroscopy": "one_qubit_coarse/check_resonator_spectroscopy.py",
    "CheckQubitSpectroscopy": "one_qubit_coarse/check_qubit_spectroscopy.py",
    "CheckRabi": "one_qubit_coarse/check_rabi.py",
    "CheckT1": "one_qubit_coarse/check_t1.py",
    "CheckRamsey": "one_qubit_coarse/check_ramsey.py",
    "CheckT2Echo": "one_qubit_coarse/check_t2_echo.py",
    "ReadoutClassification": "measurement/readout_classification.py",
}
# Outputs carry the Qubex names and units, so results from either backend share metrics.
OUTPUTS = {
    "CheckResonatorSpectroscopy": ["readout_frequency"],
    "CheckQubitSpectroscopy": ["qubit_frequency"],
    "CheckRabi": ["pi_scale", "pi_amplitude", "rabi_amplitude"],
    "CheckT1": ["t1"],
    "CheckRamsey": ["ramsey_frequency", "qubit_frequency", "t2_star"],
    "CheckT2Echo": ["t2_echo"],
    "ReadoutClassification": [
        "average_readout_fidelity",
        "readout_fidelity_0",
        "readout_fidelity_1",
        "readout_snr",
    ],
}


def listed() -> dict[str, TaskInfo]:
    clear_declared_catalog_cache()
    with isolated_task_registry("qdash_qm.tasks"):
        tasks = declared_catalog_tasks(
            PluginTaskCatalog(BACKEND.name, CATALOG, TASK_CATALOG_SOURCE)
        )
    assert tasks is not None
    return {task.name: task for task in tasks}


def test_the_backend_declares_its_task_catalog() -> None:
    assert BACKEND.task_modules == ("qdash_qm.tasks",)
    assert BACKEND.task_catalog == CATALOG


def test_catalog_lists_every_task_in_bring_up_order() -> None:
    tasks = listed()
    assert list(tasks) == TASK_ORDER
    for name, task in tasks.items():
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.output_parameters == OUTPUTS[name]
    assert tasks["CheckResonatorSpectroscopy"].input_parameters == {}
    readout = tasks["CheckT1"].input_parameters["readout_frequency"]
    assert list(tasks["CheckT1"].input_parameters) == ["readout_frequency"]
    assert readout["unit"] == "GHz"
    assert readout["resolution"] == "database_optional"
    for name in ("CheckRabi", "CheckRamsey", "CheckT2Echo", "ReadoutClassification"):
        inputs = tasks[name].input_parameters
        assert list(inputs) == ["qubit_frequency", "readout_frequency"]
        assert {spec["resolution"] for spec in inputs.values()} == {"database_optional"}
        assert {spec["unit"] for spec in inputs.values()} == {"GHz"}
    assert list(tasks["CheckQubitSpectroscopy"].input_parameters) == ["readout_frequency"]


def test_catalog_lists_the_source_file_of_each_task() -> None:
    tasks = listed()
    assert {name: task.file_path for name, task in tasks.items()} == FILE_PATHS
    # The API's sort_order="file_path" key: the measurement package sorts first.
    by_file_path = sorted(tasks.values(), key=lambda task: (task.file_path, task.name))
    assert [task.name for task in by_file_path] == [
        "ReadoutClassification",
        "CheckQubitSpectroscopy",
        "CheckRabi",
        "CheckRamsey",
        "CheckResonatorSpectroscopy",
        "CheckT1",
        "CheckT2Echo",
    ]


def test_catalog_lists_run_parameters_and_units() -> None:
    tasks = listed()
    delay = tasks["CheckT1"].run_parameters["delay_range"]
    assert delay["unit"] == "ns"
    assert delay["value_type"] == "np.arange"
    assert delay["value"] == [16, 200_000, 4_000]
    assert tasks["CheckT1"].run_parameters["n_avg"]["value"] == 500
    detuning = tasks["CheckResonatorSpectroscopy"].run_parameters["detuning_range"]
    assert detuning["unit"] == "Hz"
    assert detuning["value"] == [-5_000_000, 5_000_000, 100_000]
    drive = tasks["CheckQubitSpectroscopy"].run_parameters
    assert drive["drive_operation"]["value"] == "saturation"
    assert drive["amplitude_scale"]["value"] == 0.02
    amplitudes = tasks["CheckRabi"].run_parameters["amplitude_range"]
    assert amplitudes["value_type"] == "np.linspace"
    assert amplitudes["value"] == [0.0, 1.99, 41]
    assert tasks["CheckRamsey"].run_parameters["detuning"]["unit"] == "Hz"
    assert tasks["CheckT2Echo"].run_parameters["delay_range"]["value"] == [32, 120_032, 3_000]
    assert tasks["ReadoutClassification"].run_parameters["n_shots"]["value"] == 1_000


def test_listing_the_catalog_imports_no_control_software() -> None:
    modules = imported_modules(
        f"""
        from qdash.api.lib.task_catalog.declared import declared_catalog_tasks
        from qdash.api.lib.task_catalog.plugins import TASK_CATALOG_SOURCE, PluginTaskCatalog
        tasks = declared_catalog_tasks(
            PluginTaskCatalog("qm", {CATALOG!r}, TASK_CATALOG_SOURCE)
        )
        assert tasks is not None and len(tasks) == {len(TASK_ORDER)}, tasks
        """
    )
    assert not modules & {"qm", "quam"}
