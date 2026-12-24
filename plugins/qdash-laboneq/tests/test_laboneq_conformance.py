"""The qdash-plugin-sdk conformance kit accepts the ``laboneq`` plugin end to end.

The fake LabOne Q API (see ``conftest.make_backend``) stands in for laboneq, so the backend
lifecycle, the session, the real runtime runner, and every task run without the ``backend``
extra. NumPy, PyYAML, LabOne Q, and the plugin's backend and tasks stay out of the spec module
and its database-only manifest.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

import pytest
from helpers import device_setup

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
from qdash_laboneq.manifest import MANIFEST
from qdash_laboneq.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash_laboneq.backend import LabOneQBackend

ENTRY_POINT = "qdash_laboneq.plugin:PLUGIN"
FORBIDDEN = (
    "numpy",
    "yaml",
    "laboneq",
    "laboneq_applications",
    "zhinst",
    "qdash_laboneq.backend",
    "qdash_laboneq.tasks",
    "qdash_laboneq.analysis",
    "qdash_laboneq.templates",
)
TASKS = (
    ("laboneq", "CheckQubitSpectroscopy"),
    ("laboneq", "CheckRabi"),
    ("laboneq", "CheckRamsey"),
    ("laboneq", "CheckResonatorSpectroscopy"),
    ("laboneq", "CheckT1"),
)
# The declared catalog lists the tasks in bring-up order, as ``tasks.registry`` does.
CATALOG_TASKS = (
    ("laboneq", "CheckResonatorSpectroscopy"),
    ("laboneq", "CheckQubitSpectroscopy"),
    ("laboneq", "CheckRabi"),
    ("laboneq", "CheckT1"),
    ("laboneq", "CheckRamsey"),
)


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN, check_references=True)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)
    assert module.PLUGIN is PLUGIN


def test_manifest_conforms_and_stays_database_only() -> None:
    [backend] = PLUGIN.backends
    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="laboneq")
    assert MANIFEST.label == "Zurich Instruments LabOne Q (Experimental)"
    assert MANIFEST.capabilities == ()
    assert MANIFEST.config_tree is None
    assert MANIFEST.parameter_yaml_sync is None
    assert MANIFEST.wiring_path("laboneq-chip") is None


@pytest.mark.parametrize("mode", ["emulation", "hardware"])
def test_session_scoped_backends_are_thread_safe_on_distinct_setups(
    make_backend: Callable[..., LabOneQBackend], mode: str
) -> None:
    counter = iter(range(1_000))

    # Session-scoped backends on one setup wait for each other by design, so each worker
    # addresses its own setup: in hardware, its own Data Server and instruments.
    def factory() -> LabOneQBackend:
        n = next(counter)
        if mode == "emulation":
            return make_backend(mode, lock_scope="session", setup_name=f"s{n}")
        return make_backend(
            mode,
            lock_scope="session",
            server_host=f"ds{n}.lab.test",
            device_setup=device_setup(f"DEV2{n:04d}", f"DEV3{n:04d}"),
        )

    assert_backend_thread_safe(factory, expected_name="laboneq")


@pytest.mark.parametrize("mode", ["emulation", "hardware"])
def test_backend_and_every_task_conform_in_both_modes(
    make_backend: Callable[..., LabOneQBackend], mode: str
) -> None:
    with isolated_task_registry("qdash_laboneq.tasks"):
        tasks = importlib.import_module("qdash_laboneq.tasks")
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
            backend_factories={"laboneq": lambda: make_backend(mode)},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task acquires data, so each must save it before postprocessing.
            require_raw_data=True,
        )

    assert report == ConformanceReport(
        plugin_id="laboneq",
        entry_point_checked=True,
        manifests=("laboneq",),
        backends=("laboneq",),
        tasks=TASKS,
        catalog_tasks=CATALOG_TASKS,
    )
