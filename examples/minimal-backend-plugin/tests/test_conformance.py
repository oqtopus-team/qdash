"""Run the qdash-plugin-sdk conformance kit against this plugin."""

from __future__ import annotations

from qdash_minimal_backend.backend import MinimalLabBackend
from qdash_minimal_backend.plugin import PLUGIN

from qdash.plugin_sdk.testing import (
    assert_plugin_entry_point_isolation,
    isolated_task_registry,
    run_plugin_conformance,
)


def test_entry_point_imports_only_the_plugin_sdk() -> None:
    assert_plugin_entry_point_isolation(
        "qdash_minimal_backend.plugin:PLUGIN",
        # Add your control software's packages so the spec module never imports them.
        extra_forbidden_prefixes=("numpy", "qdash_minimal_backend.backend"),
    )


def test_plugin_conforms() -> None:
    with isolated_task_registry("qdash_minimal_backend.tasks"):
        run_plugin_conformance(
            PLUGIN,
            entry_point="qdash_minimal_backend.plugin:PLUGIN",
            backend_factories={"minimal_lab": lambda: MinimalLabBackend({})},
            check_references=True,
        )
