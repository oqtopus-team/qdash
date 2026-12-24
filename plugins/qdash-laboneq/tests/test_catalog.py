"""The API task catalog lists the LabOne Q tasks from source, without importing them or laboneq."""

from __future__ import annotations

from pathlib import Path

from isolation import imported_modules

from qdash.api.lib.task_catalog import ConstantCollector, default_import_roots, discover_tasks
from qdash.api.lib.task_catalog.plugins import resolve_module_source

SRC = Path(__file__).resolve().parents[1] / "src"
TASKS_DIR = SRC / "qdash_laboneq" / "tasks"

# Outputs carry the Qubex names and units, so results from either backend share metrics.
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


def discover():
    collector = ConstantCollector(import_roots=(SRC, *default_import_roots()))
    return discover_tasks(SRC, TASKS_DIR, collector, include_package_init=True)


def test_catalog_lists_the_tasks_from_source() -> None:
    discovery = discover()
    assert discovery.documentation_errors == []
    tasks = {task.name: task for task in discovery.tasks}
    assert set(tasks) == set(OUTPUTS)
    for name, task in tasks.items():
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
        assert task.output_parameters == OUTPUTS[name]
        assert list(task.input_parameters) == INPUTS[name]
        for spec in task.input_parameters.values():
            assert spec["resolution"] == "database_optional"
    assert tasks["CheckT1"].input_parameters["qubit_frequency"]["unit"] == "GHz"


def test_catalog_reads_run_parameters_and_units() -> None:
    tasks = {task.name: task for task in discover().tasks}
    detuning = tasks["CheckResonatorSpectroscopy"].run_parameters["detuning_range"]
    assert detuning["unit"] == "Hz"
    assert detuning["value_type"] == "np.arange"
    assert detuning["value"] == (-5_000_000, 5_000_000, 100_000)
    delay = tasks["CheckT1"].run_parameters["delay_range"]
    assert (delay["unit"], delay["value_type"], delay["value"]) == (
        "ns",
        "np.linspace",
        (0, 120_000, 61),
    )
    assert tasks["CheckRabi"].run_parameters["amplitude_range"]["value"] == (0.0, 1.0, 41)
    assert tasks["CheckRamsey"].run_parameters["detuning"]["unit"] == "Hz"
    assert tasks["CheckRamsey"].run_parameters["count"]["value"] == 1024


def test_the_task_module_resolves_to_its_package_directory() -> None:
    assert resolve_module_source("qdash_laboneq.tasks") == [(TASKS_DIR, None)]


def test_catalog_parsing_imports_no_plugin_code() -> None:
    modules = imported_modules(
        f"""
        from pathlib import Path
        from qdash.api.lib.task_catalog import (
            ConstantCollector, default_import_roots, discover_tasks,
        )
        src = Path({str(SRC)!r})
        collector = ConstantCollector(import_roots=(src, *default_import_roots()))
        tasks = discover_tasks(
            src, src / "qdash_laboneq" / "tasks", collector, include_package_init=True
        ).tasks
        assert len(tasks) == 5, tasks
        """
    )
    assert not modules & {"qdash_laboneq", "laboneq", "laboneq_applications"}
