"""Run the qdash-plugin-sdk conformance kit against this plugin."""

from __future__ import annotations

from qdash_minimal_backend.backend import MinimalLabBackend
from qdash_minimal_backend.plugin import MANIFEST, PLUGIN

from qdash.plugin_sdk.testing import (
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    isolated_task_registry,
    run_plugin_conformance,
)

ENTRY_POINT = "qdash_minimal_backend.plugin:PLUGIN"
# Add your control software's packages so the spec module never imports them.
FORBIDDEN = ("numpy", "qdash_minimal_backend.backend", "qdash_minimal_backend.tasks")


def test_entry_point_imports_only_the_plugin_sdk() -> None:
    assert_plugin_entry_point_isolation(ENTRY_POINT, extra_forbidden_prefixes=FORBIDDEN)


def test_manifest_ships_its_topologies() -> None:
    assert_manifest_conforms(MANIFEST, expected_name="minimal_lab")


def test_plugin_conforms() -> None:
    with isolated_task_registry("qdash_minimal_backend.tasks"):
        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={"minimal_lab": lambda: MinimalLabBackend({"chip_id": "lab-chip"})},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report.manifests == ("minimal_lab",)
    assert report.tasks == (("minimal_lab", "CheckRabi"), ("minimal_lab", "CheckResonator"))
    assert report.catalog_tasks == (
        ("minimal_lab", "CheckResonator"),
        ("minimal_lab", "CheckRabi"),
    )
    assert report.knowledge == ("minimal-lab-tasks",)
