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


TASK_DIRECTORIES = {
    "CheckResonatorSpectroscopy": "one_qubit_coarse/",
    "CheckQubitSpectroscopy": "one_qubit_coarse/",
    "CheckRabi": "one_qubit_coarse/",
    "CheckT1": "one_qubit_coarse/",
    "CheckRamsey": "one_qubit_coarse/",
    "CheckT2Echo": "one_qubit_coarse/",
    "ReadoutClassification": "measurement/",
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


def test_catalog_lists_the_tasks_from_source():
    discovery = discover()
    assert discovery.documentation_errors == []
    tasks = {task.name: task for task in discovery.tasks}
    assert set(tasks) == set(TASK_DIRECTORIES)
    for name, task in tasks.items():
        assert task.task_type == "qubit"
        assert task.documentation is not None
        assert task.description == task.documentation.description
        assert task.file_path.startswith(TASK_DIRECTORIES[name]), task.file_path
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
    drive = tasks["CheckQubitSpectroscopy"].run_parameters
    assert drive["drive_operation"]["value"] == "saturation"
    assert drive["amplitude_scale"]["value"] == 0.02
    amplitudes = tasks["CheckRabi"].run_parameters["amplitude_range"]
    assert amplitudes["value_type"] == "np.linspace"
    assert amplitudes["value"] == (0.0, 1.99, 41)
    assert tasks["CheckRamsey"].run_parameters["detuning"]["unit"] == "Hz"
    assert tasks["CheckT2Echo"].run_parameters["delay_range"]["value"] == (32, 120_032, 3_000)
    assert tasks["ReadoutClassification"].run_parameters["n_shots"]["value"] == 1_000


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
        assert len(tasks) == 7, tasks
        """
    )
    assert not modules & {"qdash_qm", "qm", "quam"}
