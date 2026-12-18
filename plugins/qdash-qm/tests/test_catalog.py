"""The API task catalog lists the QM tasks from source, without importing them or qm-qua."""

from __future__ import annotations

from pathlib import Path

from isolation import imported_modules

from qdash.api.lib.task_catalog import ConstantCollector, default_import_roots, discover_tasks
from qdash.api.lib.task_catalog.plugins import resolve_module_source

SRC = Path(__file__).resolve().parents[1] / "src"
TASKS_DIR = SRC / "qdash_qm" / "tasks"


def discover():
    collector = ConstantCollector(import_roots=(SRC, *default_import_roots()))
    return discover_tasks(SRC, TASKS_DIR, collector, include_package_init=True)


def test_catalog_lists_the_tasks_from_source():
    discovery = discover()
    assert discovery.documentation_errors == []
    tasks = {task.name: task for task in discovery.tasks}
    assert set(tasks) == {"CheckResonatorSpectroscopy", "CheckT1"}
    for task in tasks.values():
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.file_path.startswith("one_qubit_coarse/"), task.file_path
    assert tasks["CheckResonatorSpectroscopy"].input_parameters == {}
    readout = tasks["CheckT1"].input_parameters["readout_frequency"]
    assert list(tasks["CheckT1"].input_parameters) == ["readout_frequency"]
    assert readout["unit"] == "GHz"
    assert readout["resolution"] == "database_optional"
    assert tasks["CheckResonatorSpectroscopy"].output_parameters == ["readout_frequency"]
    assert tasks["CheckT1"].output_parameters == ["t1"]


def test_catalog_reads_run_parameters_and_units():
    tasks = {task.name: task for task in discover().tasks}
    delay = tasks["CheckT1"].run_parameters["delay_range"]
    assert delay["unit"] == "ns"
    assert delay["value_type"] == "np.arange"
    assert delay["value"] == (16, 200_000, 4_000)
    assert tasks["CheckT1"].run_parameters["n_avg"]["value"] == 500
    detuning = tasks["CheckResonatorSpectroscopy"].run_parameters["detuning_range"]
    assert detuning["unit"] == "Hz"
    assert detuning["value"] == (-5_000_000, 5_000_000, 100_000)


def test_the_task_module_resolves_to_its_package_directory():
    # The suite runs with the plugin's src on sys.path, as an editable install would put it.
    assert resolve_module_source("qdash_qm.tasks") == [(TASKS_DIR, None)]


def test_catalog_parsing_imports_no_plugin_code():
    modules = imported_modules(
        f"""
        from pathlib import Path
        from qdash.api.lib.task_catalog import (
            ConstantCollector, default_import_roots, discover_tasks,
        )
        src = Path({str(SRC)!r})
        collector = ConstantCollector(import_roots=(src, *default_import_roots()))
        tasks = discover_tasks(
            src, src / "qdash_qm" / "tasks", collector, include_package_init=True
        ).tasks
        assert len(tasks) == 2, tasks
        """
    )
    assert not modules & {"qdash_qm", "qm", "quam"}
