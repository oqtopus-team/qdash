"""The qdash-plugin-sdk conformance kit accepts the ``qm`` plugin end to end.

The offline runner (see ``conftest.make_backend``) stands in for qm-qua and QuAM, so the
backend lifecycle, the cluster session, and every task run without them installed. NumPy,
qm-qua, QuAM, and the plugin's backend and tasks stay out of the spec module and its
database-only manifest.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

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
from qdash_qm.manifest import MANIFEST
from qdash_qm.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash_qm.backend import QMBackend

ENTRY_POINT = "qdash_qm.plugin:PLUGIN"
FORBIDDEN = (
    "numpy",
    "yaml",
    "qm",
    "quam",
    "qdash_qm.backend",
    "qdash_qm.tasks",
    "qdash_qm.analysis",
    "qdash_qm.templates",
)
# The declared catalog lists the tasks in bring-up order, as ``tasks.registry`` does.
CATALOG_TASKS = (
    ("qm", "CheckResonatorSpectroscopy"),
    ("qm", "CheckQubitSpectroscopy"),
    ("qm", "CheckRabi"),
    ("qm", "CheckT1"),
    ("qm", "CheckRamsey"),
    ("qm", "CheckT2Echo"),
    ("qm", "ReadoutClassification"),
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN, check_references=True)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)
    assert module.PLUGIN is PLUGIN


def test_manifest_conforms_and_stays_database_only() -> None:
    [backend] = PLUGIN.backends
    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qm")
    assert MANIFEST.label == "Quantum Machines (Experimental)"
    assert MANIFEST.capabilities == ()
    assert MANIFEST.config_tree is None
    assert MANIFEST.parameter_yaml_sync is None
    assert MANIFEST.wiring_path("qm-chip") is None


def test_session_scoped_backends_are_thread_safe_on_distinct_clusters(
    make_backend: Callable[..., QMBackend],
) -> None:
    counter = iter(range(1_000))

    # Session-scoped backends on one cluster would wait for each other by design, so each
    # worker addresses its own cluster.
    def factory() -> QMBackend:
        return make_backend(lock_scope="session", cluster_name=f"c{next(counter)}")

    assert_backend_thread_safe(factory, expected_name="qm")


def test_backend_and_every_task_conform_on_the_offline_runner(
    make_backend: Callable[..., QMBackend],
) -> None:
    with isolated_task_registry("qdash_qm.tasks"):
        tasks = importlib.import_module("qdash_qm.tasks")
        backend = make_backend()
        backend.connect()
        for task_cls in tasks.ALL_TASKS:
            post = assert_task_conforms(task_cls, backend=backend, require_raw_data=True)
            assert post is not None
            assert post.output_parameters
        backend.disconnect()

        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={"qm": make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report == ConformanceReport(
        plugin_id="qm",
        entry_point_checked=True,
        manifests=("qm",),
        backends=("qm",),
        tasks=(
            ("qm", "CheckQubitSpectroscopy"),
            ("qm", "CheckRabi"),
            ("qm", "CheckRamsey"),
            ("qm", "CheckResonatorSpectroscopy"),
            ("qm", "CheckT1"),
            ("qm", "CheckT2Echo"),
            ("qm", "ReadoutClassification"),
        ),
        catalog_tasks=CATALOG_TASKS,
    )
