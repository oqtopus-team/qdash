"""The API-side behavior of the ``qubex_emulator`` backend.

``qdash-qubex-emulator`` publishes :data:`MANIFEST` in its ``qdash.plugins`` spec.
The API reads it without importing the backend adapter, the simulator, or the ``qubex``
library, so this module imports only the ``qdash_qubex`` configuration tree layer and the
pure-Python device description in :mod:`qdash_qubex_emulator.device`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from qdash.plugin_sdk import (
    BackendManifest,
    ConfigPreset,
    ConfigTreeSpec,
)
from qdash_qubex.config.chip_setup import qubex_chip_setup_spec
from qdash_qubex.config.paths import qubex_wiring_path, resolve_qubex_config_dir
from qdash_qubex.config.preflight import QUBEX_SESSION_RUN_POLICY
from qdash_qubex.config.seed_import import QUBEX_SEED_IMPORT
from qdash_qubex.device_topology import DEVICE_TOPOLOGY_NOTE_READER
from qdash_qubex.reanalysis import REANALYSIS
from qdash_qubex.task_catalog_helpers import TASK_CATALOG_PARAMETER_HELPERS
from qdash_qubex_emulator import device

EMULATOR_PRESET: Final = ConfigPreset(
    preset_id="qubex_emulator",
    name="Virtual Qubex emulator device",
    description=(
        "16 simulated qubits on 4 MUXes, each MUX wired to its own virtual QuEL-1 box. "
        "No hardware is contacted; the Qubex emulator backend simulates the device."
    ),
    deployment_backend="qubex_emulator",
    topology_id=device.EMULATOR_DEVICE_TOPOLOGY_ID,
    n_qubits=device.EMULATOR_DEVICE_QUBITS,
    mux_count=device.EMULATOR_DEVICE_MUXES,
    workflow_template_id="qubex_emulator_calibration",
    # The simulator's readout and drive settings. Measured values (qubit and resonator
    # frequencies, coherence, ...) stay empty; QubexEmulatorBringUp and the calibration chain
    # record them.
    param_value_generators=(
        (
            "readout_frequency.yaml",
            lambda qubit: device.emulator_device_value(device.EMULATOR_READOUT_FREQUENCIES, qubit),
        ),
        (
            "control_frequency.yaml",
            lambda qubit: device.emulator_device_value(device.EMULATOR_QUBIT_FREQUENCIES, qubit),
        ),
        ("readout_amplitude.yaml", lambda _: device.EMULATOR_READOUT_AMPLITUDE),
        ("control_amplitude.yaml", lambda _: device.EMULATOR_CONTROL_AMPLITUDE),
    ),
)
"""The 16-qubit, 4-MUX virtual device the simulator runs, offered when a chip is created."""

FLOW_TEMPLATES_DIR: Final = Path(__file__).resolve().parent / "templates"
"""The emulator's flow templates and their ``templates.json`` index."""


def flow_templates_dir() -> Path:
    """Return the directory of the flow templates this backend contributes."""
    return FLOW_TEMPLATES_DIR


TASK_CATALOG_PATH: Final = Path(__file__).resolve().parent / "task_catalog.json"
"""The generated catalog the API serves the emulator's tasks from, inherited ones included."""


def task_catalog_path() -> Path:
    """Return the generated task catalog of this backend's bundled task package."""
    return TASK_CATALOG_PATH


MANIFEST: Final = BackendManifest(
    name="qubex_emulator",
    label="Qubex emulator",
    source_dependencies=("qdash_qubex", "qdash_qubex_emulator"),
    bundled_task_module="qdash_qubex_emulator.tasks",
    bundled_task_catalog_resolver=task_catalog_path,
    # The emulator runs the Qubex class of each configured task it does not implement itself.
    inherits_tasks_from="qubex",
    flow_templates_dir_resolver=flow_templates_dir,
    default_two_qubit_planner="identity",
    capabilities=(
        ConfigTreeSpec(
            root_resolver=resolve_qubex_config_dir,
            wiring_path_resolver=qubex_wiring_path,
        ),
        qubex_chip_setup_spec(presets=(EMULATOR_PRESET,)),
        QUBEX_SEED_IMPORT,
        QUBEX_SESSION_RUN_POLICY,
        # The emulator runs the Qubex spectroscopy tasks, so their results re-analyze alike.
        REANALYSIS,
        # The emulator writes Qubex calibration notes, so the device topology reads them alike.
        DEVICE_TOPOLOGY_NOTE_READER,
        # The emulator's task sources call the Qubex parameter helpers too.
        TASK_CATALOG_PARAMETER_HELPERS,
    ),
)
"""Manifest of the ``qubex_emulator`` backend.

The simulator reads the same Qubex configuration tree as hardware, but its results are never
written back to the tree or published, and it drives any MUX layout.
"""

__all__ = [
    "EMULATOR_PRESET",
    "FLOW_TEMPLATES_DIR",
    "MANIFEST",
    "TASK_CATALOG_PATH",
    "flow_templates_dir",
    "task_catalog_path",
]
