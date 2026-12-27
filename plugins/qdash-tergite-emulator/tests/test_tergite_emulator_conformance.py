"""The qdash-plugin-sdk conformance kit accepts the ``tergite_emulator`` plugin end to end.

The fake Tergite session (see ``conftest.make_backend``) stands in for tergite-tuner, so the
backend lifecycle and every task run without it installed. tergite-tuner, NumPy, and the
plugin's backend, tasks, and flow templates stay out of the spec module and its database-only
manifest.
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
from qdash_tergite_emulator.manifest import MANIFEST
from qdash_tergite_emulator.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import CalibrationStore

    from qdash_tergite_emulator.backend import TergiteEmulatorBackend

ENTRY_POINT = "qdash_tergite_emulator.plugin:PLUGIN"
FORBIDDEN = (
    "numpy",
    "tergite_tuner",
    "quantify_scheduler",
    "xarray",
    "matplotlib",
    "qdash_tergite_emulator.backend",
    "qdash_tergite_emulator.tasks",
    "qdash_tergite_emulator.templates",
)
# The declared catalog lists the tasks in bring-up order, as ``tasks.registry`` does.
CATALOG_TASKS = (
    ("tergite_emulator", "CheckResonatorSpectroscopy"),
    ("tergite_emulator", "CheckQubitSpectroscopy"),
    ("tergite_emulator", "CheckRabi"),
    ("tergite_emulator", "CheckRamsey"),
    ("tergite_emulator", "CheckT1"),
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)

    assert module.PLUGIN is PLUGIN


def test_manifest_conforms_and_stays_database_only() -> None:
    [backend] = PLUGIN.backends

    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="tergite_emulator")
    # No capability: no configuration tree, YAML write-back, or wiring file.
    assert MANIFEST.capabilities == ()
    assert MANIFEST.config_tree is None
    assert MANIFEST.parameter_yaml_sync is None
    assert MANIFEST.wiring_path("emu") is None


def test_backend_and_every_task_conform_on_the_fake_session(
    make_backend: Callable[[], TergiteEmulatorBackend], store: CalibrationStore
) -> None:
    with isolated_task_registry("qdash_tergite_emulator.tasks"):
        tasks = importlib.import_module("qdash_tergite_emulator.tasks.registry")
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
            backend_factories={"tergite_emulator": make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report == ConformanceReport(
        plugin_id="tergite_emulator",
        entry_point_checked=True,
        manifests=("tergite_emulator",),
        backends=("tergite_emulator",),
        tasks=(
            ("tergite_emulator", "CheckQubitSpectroscopy"),
            ("tergite_emulator", "CheckRabi"),
            ("tergite_emulator", "CheckRamsey"),
            ("tergite_emulator", "CheckResonatorSpectroscopy"),
            ("tergite_emulator", "CheckT1"),
        ),
        catalog_tasks=CATALOG_TASKS,
    )
