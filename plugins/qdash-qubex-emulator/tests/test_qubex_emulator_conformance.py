"""The qdash-plugin-sdk conformance kit accepts the ``qubex_emulator`` plugin's spec and manifest.

The spec module reuses the ``qdash_qubex`` configuration tree layer but must not import the
``qubex`` library, the simulator, or either plugin's backend and task modules.
"""

from __future__ import annotations

from qdash.plugin_sdk.testing import (
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_valid_plugin_spec,
)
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
