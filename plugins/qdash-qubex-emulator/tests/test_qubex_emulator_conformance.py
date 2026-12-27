"""The qdash-plugin-sdk conformance kit accepts the ``qubex_emulator`` plugin end to end.

The spec module reuses the ``qdash_qubex`` configuration tree layer but must not import the
``qubex`` library, the simulator, or either plugin's backend and task modules.
``run_plugin_conformance`` builds the backend on the in-process simulator, which needs no
hardware and no configuration files, drives its lifecycle on this thread and on worker threads,
and runs every task the plugin implements, ``QubexEmulatorBringUp``. The Qubex tasks the backend
borrows through ``inherits_tasks_from`` are the ``qubex`` plugin's, and its suite checks them.
"""

from __future__ import annotations

import importlib
import json
import math

import pytest

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BaseTask, ChipSetupSpec, ConfigTreeSpec
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_backend_conforms,
    assert_plugin_entry_point_isolation,
    assert_task_catalog_conforms,
    assert_task_conforms,
    isolated_task_registry,
    run_plugin_conformance,
)
from qdash_qubex_emulator import device
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.manifest import EMULATOR_PRESET, MANIFEST, task_catalog_path
from qdash_qubex_emulator.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

ENTRY_POINT = "qdash_qubex_emulator.plugin:PLUGIN"
TASK_PACKAGE = "qdash_qubex_emulator.tasks"
FORBIDDEN = (
    "qubex",
    "qxcore",
    "qxsimulator",
    "numpy",
    "scipy",
    "pint",
    "plotly",
    "qdash_qubex.backend",
    "qdash_qubex.tasks",
    "qdash_qubex_emulator.backend",
    "qdash_qubex_emulator.tasks",
    "qdash_qubex_emulator.templates",
)


def make_backend() -> QubexEmulatorBackend:
    return QubexEmulatorBackend({"task_type": "qubit", "qids": ["0", "1"], "chip_id": "64Q"})


def test_plugin_conforms_on_the_simulator() -> None:
    with isolated_task_registry("qdash_qubex_emulator"):
        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={"qubex_emulator": make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
        )

    assert report == ConformanceReport(
        plugin_id="qubex_emulator",
        entry_point_checked=True,
        manifests=("qubex_emulator",),
        backends=("qubex_emulator",),
        tasks=(("qubex_emulator", "QubexEmulatorBringUp"),),
    )


def test_spec_declares_one_backend_on_the_published_contract() -> None:
    [backend] = PLUGIN.backends

    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)
    assert backend.name == "qubex_emulator"
    assert backend.adapter == "qdash_qubex_emulator.backend:QubexEmulatorBackend"
    assert backend.task_modules == (TASK_PACKAGE,)
    assert backend.manifest is MANIFEST
    assert MANIFEST.bundled_task_module == TASK_PACKAGE
    assert MANIFEST.inherits_tasks_from == "qubex"
    # The simulator reads the Qubex tree but never writes results back or checks MUX layout.
    assert MANIFEST.config_tree is not None
    assert isinstance(MANIFEST.get_capability(ConfigTreeSpec), ConfigTreeSpec)
    assert MANIFEST.parameter_yaml_sync is None


@pytest.mark.parametrize("module", ["qdash_qubex_emulator.plugin", "qdash_qubex_emulator.manifest"])
def test_spec_and_manifest_modules_import_neither_qubex_nor_the_simulator(module: str) -> None:
    # A fresh interpreter, so modules this suite already imported cannot hide an eager import.
    assert_plugin_entry_point_isolation(module, extra_forbidden_prefixes=FORBIDDEN)


def test_emulator_preset_describes_the_simulated_device() -> None:
    chip_setup = MANIFEST.get_capability(ChipSetupSpec)
    assert chip_setup is not None
    assert chip_setup.presets == (EMULATOR_PRESET,)

    assert EMULATOR_PRESET.deployment_backend == "qubex_emulator"
    assert EMULATOR_PRESET.topology_id == device.EMULATOR_DEVICE_TOPOLOGY_ID
    assert EMULATOR_PRESET.n_qubits == device.EMULATOR_DEVICE_QUBITS
    assert EMULATOR_PRESET.mux_count * device.EMULATOR_DEVICE_QUBITS_PER_MUX == (
        EMULATOR_PRESET.n_qubits
    )
    generators = dict(EMULATOR_PRESET.param_value_generators)
    assert len(generators) == len(EMULATOR_PRESET.param_value_generators)
    for qubit in range(EMULATOR_PRESET.n_qubits):
        values = {name: generator(qubit) for name, generator in generators.items()}
        assert all(math.isfinite(value) for value in values.values())
        assert values["control_frequency.yaml"] == device.emulator_device_value(
            device.EMULATOR_QUBIT_FREQUENCIES, qubit
        )
        assert values["readout_frequency.yaml"] == device.emulator_device_value(
            device.EMULATOR_READOUT_FREQUENCIES, qubit
        )


def test_flow_templates_are_indexed_and_include_the_preset_workflow() -> None:
    directory = MANIFEST.resolve_flow_templates_dir()
    assert directory is not None
    index = json.loads((directory / "templates.json").read_text(encoding="utf-8"))

    assert EMULATOR_PRESET.workflow_template_id in {entry["id"] for entry in index}
    for entry in index:
        assert entry["backend"] == "qubex_emulator"
        source = (directory / entry["filename"]).read_text(encoding="utf-8")
        assert f"def {entry['function_name']}(" in source


def test_task_catalog_lists_own_and_inherited_qubex_tasks() -> None:
    listed = assert_task_catalog_conforms(
        "qdash_qubex_emulator.manifest:task_catalog_path", backend="qubex_emulator"
    )
    with isolated_task_registry("qdash_qubex.tasks", TASK_PACKAGE):
        own = {task.name for task in importlib.import_module(TASK_PACKAGE).ALL_TASKS}
        importlib.import_module("qdash_qubex.tasks")
        qubex = set(BaseTask.registry["qubex"])

    assert task_catalog_path().is_file()
    assert len(listed) == len(set(listed))
    assert own <= set(listed)
    # Every other entry is a Qubex task the backend borrows, never a copy of one.
    assert set(listed) - own <= qubex
    assert not own & qubex


def test_backend_connects_to_the_in_process_simulator() -> None:
    backend = make_backend()
    backend.connect()
    try:
        experiment = backend.get_instance()
        assert experiment.is_qubex_emulator
        assert experiment.get_qubit_label(1) == "Q01"
    finally:
        backend.disconnect()

    assert not backend.is_connected
    assert_backend_conforms(make_backend(), expected_name="qubex_emulator")


def test_bring_up_publishes_the_simulated_device_parameters() -> None:
    with isolated_task_registry(TASK_PACKAGE):
        from qdash_qubex_emulator.tasks import QubexEmulatorBringUp

        backend = make_backend()
        backend.connect()
        try:
            post = assert_task_conforms(QubexEmulatorBringUp, backend=backend, qid="1")
        finally:
            backend.disconnect()

    assert post is not None
    outputs = {name: parameter.value for name, parameter in post.output_parameters.items()}
    assert set(outputs) == set(QubexEmulatorBringUp.output_spec)
    assert outputs["qubit_frequency"] == pytest.approx(
        device.emulator_device_value(device.EMULATOR_QUBIT_FREQUENCIES, 1)
    )
    assert outputs["readout_frequency"] == outputs["resonator_frequency"]
    assert outputs["readout_amplitude"] == pytest.approx(device.EMULATOR_READOUT_AMPLITUDE)
    assert outputs["control_amplitude"] == pytest.approx(device.EMULATOR_CONTROL_AMPLITUDE)
    assert len(post.figures) == 1
