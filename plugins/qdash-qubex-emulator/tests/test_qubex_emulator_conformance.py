"""The qdash-plugin-sdk conformance kit accepts the ``qubex_emulator`` plugin end to end.

The spec module reuses the ``qdash_qubex`` configuration tree layer but must not import the
``qubex`` library, the simulator, or either plugin's backend and task modules. Resolving the
spec's references imports the adapter and task modules. The backend checks drive the
in-process simulator, which needs no hardware and no configuration files.
"""

from __future__ import annotations

from qdash.plugin_sdk.testing import (
    assert_backend_conforms,
    assert_backend_thread_safe,
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_valid_plugin_spec,
    isolated_task_registry,
)
from qdash_qubex_emulator.backend import QubexEmulatorBackend
from qdash_qubex_emulator.manifest import MANIFEST
from qdash_qubex_emulator.plugin import PLUGIN

FORBIDDEN = (
    "qubex",
    "numpy",
    "scipy",
    "pint",
    "qdash_qubex.backend",
    "qdash_qubex.tasks",
    "qdash_qubex_emulator.backend",
    "qdash_qubex_emulator.tasks",
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(
        "qdash_qubex_emulator.plugin:PLUGIN", extra_forbidden_prefixes=FORBIDDEN
    )

    assert module.PLUGIN is PLUGIN


def test_manifest_conforms() -> None:
    [backend] = PLUGIN.backends

    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qubex_emulator")


def test_spec_references_resolve() -> None:
    # Imports the adapter and every task module, and resolves the bundled task catalog.
    with isolated_task_registry("qdash_qubex.tasks", "qdash_qubex_emulator.tasks"):
        assert_valid_plugin_spec(PLUGIN, check_references=True)


def _make_backend() -> QubexEmulatorBackend:
    return QubexEmulatorBackend({"task_type": "qubit", "qids": ["0", "1"], "chip_id": "64Q"})


def test_backend_conforms_on_the_simulator() -> None:
    assert_backend_conforms(_make_backend(), expected_name="qubex_emulator")


def test_backend_builds_and_connects_on_worker_threads() -> None:
    # parallel_by_mux drives one emulator backend per worker thread.
    assert_backend_thread_safe(_make_backend, workers=4, expected_name="qubex_emulator")
