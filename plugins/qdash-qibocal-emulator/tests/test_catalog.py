"""The API task catalog lists the Qibocal tasks from source, without importing them."""

from __future__ import annotations

from pathlib import Path

from isolation import imported_modules

from qdash.api.lib.task_catalog import ConstantCollector, default_import_roots, discover_tasks
from qdash.api.lib.task_catalog.plugins import resolve_module_source

SRC = Path(__file__).resolve().parents[1] / "src"
TASKS_DIR = SRC / "qdash_qibocal_emulator" / "tasks"


def discover():
    collector = ConstantCollector(import_roots=(SRC, *default_import_roots()))
    return discover_tasks(SRC, TASKS_DIR, collector, include_package_init=True)


def test_catalog_lists_the_four_tasks_from_source():
    discovery = discover()
    assert discovery.documentation_errors == []
    tasks = {task.name: task for task in discovery.tasks}
    assert set(tasks) == {
        "CheckResonatorSpectroscopy",
        "CheckQubitSpectroscopy",
        "CheckRabi",
        "CheckT1",
    }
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


def test_catalog_reads_parameter_units_and_defaults():
    tasks = {task.name: task for task in discover().tasks}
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
    assert delay["value"] == (16, 200_000, 4_000)


def test_the_task_module_resolves_to_its_package_directory():
    # The suite runs with the plugin's src on sys.path, as an editable install would put it.
    assert resolve_module_source("qdash_qibocal_emulator.tasks") == [(TASKS_DIR, None)]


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
            src, src / "qdash_qibocal_emulator" / "tasks", collector, include_package_init=True
        ).tasks
        assert len(tasks) == 4, tasks
        """
    )
    assert not modules & {"qdash_qibocal_emulator", "qibocal", "qibolab", "qibo"}
