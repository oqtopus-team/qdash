"""The qdash-plugin-sdk conformance kit accepts the ``qblox`` plugin end to end.

The fake HardwareAgent stands in for qblox-scheduler, so the backend lifecycle and every task
run in both modes without it installed. NumPy, qblox-scheduler, and the plugin's backend and
tasks stay out of the spec module and its database-only manifest.
"""

from __future__ import annotations

import importlib

import pytest

from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_backend_thread_safe,
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_task_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
    run_plugin_conformance,
)
from qdash_qblox.manifest import MANIFEST
from qdash_qblox.plugin import PLUGIN

ENTRY_POINT = "qdash_qblox.plugin:PLUGIN"
FORBIDDEN = (
    "numpy",
    "qblox_scheduler",
    "qblox_instruments",
    "qcodes",
    "qdash_qblox.backend",
    "qdash_qblox.tasks",
    "qdash_qblox.analysis",
    "qdash_qblox.templates",
)
TASKS = (
    ("qblox", "CheckQubitSpectroscopy"),
    ("qblox", "CheckRabi"),
    ("qblox", "CheckRamsey"),
    ("qblox", "CheckResonatorSpectroscopy"),
    ("qblox", "CheckT1"),
)
# The declared catalog lists the tasks in bring-up order, as ``tasks.registry`` does.
CATALOG_TASKS = (
    ("qblox", "CheckResonatorSpectroscopy"),
    ("qblox", "CheckQubitSpectroscopy"),
    ("qblox", "CheckRabi"),
    ("qblox", "CheckT1"),
    ("qblox", "CheckRamsey"),
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN, check_references=True)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)
    assert module.PLUGIN is PLUGIN


def test_manifest_conforms_and_stays_database_only() -> None:
    [backend] = PLUGIN.backends
    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qblox")
    assert MANIFEST.label == "Qblox (Experimental)"
    assert MANIFEST.capabilities == ()
    assert MANIFEST.config_tree is None
    assert MANIFEST.wiring_path("qblox-chip") is None


def test_session_scoped_backends_are_thread_safe(make_backend) -> None:
    counter = iter(range(1_000))

    # Session-scoped backends on one Cluster would wait for each other by design, so each
    # worker addresses its own.
    def factory():
        index = next(counter)
        from conftest import hardware_documents

        hardware, device = hardware_documents(f"192.0.2.{index % 250 + 1}")
        hardware["hardware_description"]["cluster0"]["ip"] = f"192.0.2.{index % 250 + 1}"
        return make_backend(
            "hardware", lock_scope="session", hardware_config=hardware, quantum_device=device
        )

    assert_backend_thread_safe(factory, expected_name="qblox")


@pytest.mark.parametrize("mode", ["dummy", "hardware"])
def test_backend_and_every_task_conform(make_backend, mode) -> None:
    with isolated_task_registry("qdash_qblox.tasks"):
        tasks = importlib.import_module("qdash_qblox.tasks")
        backend = make_backend(mode)
        backend.connect()
        for task_cls in tasks.ALL_TASKS:
            post = assert_task_conforms(task_cls, backend=backend, require_raw_data=True)
            assert post is not None
            assert post.output_parameters
        backend.disconnect()

        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={"qblox": lambda config=None: make_backend(mode)},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            require_raw_data=True,
        )

    assert report == ConformanceReport(
        plugin_id="qblox",
        entry_point_checked=True,
        manifests=("qblox",),
        backends=("qblox",),
        tasks=TASKS,
        catalog_tasks=CATALOG_TASKS,
    )
