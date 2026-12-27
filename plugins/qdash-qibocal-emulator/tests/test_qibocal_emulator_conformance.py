"""The qdash-plugin-sdk conformance kit accepts the ``qibocal_emulator`` plugin end to end.

The fake emulator session (see ``conftest.make_backend``) stands in for Qibocal and Qibolab, so
the backend lifecycle and every task run without either installed. Qibocal, Qibolab, Qibo,
NumPy, and the flow templates stay out of the spec module and its database-only manifest.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_task_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
    run_plugin_conformance,
)
from qdash_qibocal_emulator.manifest import MANIFEST
from qdash_qibocal_emulator.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import CalibrationStore

    from qdash_qibocal_emulator.backend import QibocalEmulatorBackend

ENTRY_POINT = "qdash_qibocal_emulator.plugin:PLUGIN"
FORBIDDEN = (
    "numpy",
    "qibo",
    "qibocal",
    "qibolab",
    "qdash_qibocal_emulator.backend",
    "qdash_qibocal_emulator.tasks",
    "qdash_qibocal_emulator.templates",
)
# The declared catalog lists the tasks in bring-up order, as ``tasks.registry`` does.
CATALOG_TASKS = (
    ("qibocal_emulator", "CheckResonatorSpectroscopy"),
    ("qibocal_emulator", "CheckQubitSpectroscopy"),
    ("qibocal_emulator", "CheckRabi"),
    ("qibocal_emulator", "CheckT1"),
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)

    assert module.PLUGIN is PLUGIN


def test_manifest_conforms_and_stays_database_only() -> None:
    [backend] = PLUGIN.backends

    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qibocal_emulator")
    # No capability: no configuration tree, YAML write-back, or wiring file.
    assert MANIFEST.capabilities == ()
    assert MANIFEST.config_tree is None
    assert MANIFEST.parameter_yaml_sync is None
    assert MANIFEST.wiring_path("emu") is None


def test_backend_and_every_task_conform_on_the_fake_emulator(
    make_backend: Callable[[], QibocalEmulatorBackend], store: CalibrationStore
) -> None:
    with isolated_task_registry("qdash_qibocal_emulator.tasks"):
        tasks = importlib.import_module("qdash_qibocal_emulator.tasks.registry")
        # Each task reads what the one before it stored, so calibrate qubit 0 in order first.
        backend = make_backend()
        backend.connect()
        for task_cls in tasks.ONE_QUBIT_COARSE_TASKS:
            post = assert_task_conforms(task_cls, backend=backend, require_raw_data=True)
            assert post is not None
            store.publish("0", post.output_parameters)
        backend.disconnect()

        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={"qibocal_emulator": make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report == ConformanceReport(
        plugin_id="qibocal_emulator",
        entry_point_checked=True,
        manifests=("qibocal_emulator",),
        backends=("qibocal_emulator",),
        tasks=(
            ("qibocal_emulator", "CheckQubitSpectroscopy"),
            ("qibocal_emulator", "CheckRabi"),
            ("qibocal_emulator", "CheckResonatorSpectroscopy"),
            ("qibocal_emulator", "CheckT1"),
        ),
        catalog_tasks=CATALOG_TASKS,
    )
