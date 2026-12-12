"""The qdash-plugin-sdk conformance kit accepts the ``qubex`` plugin's spec and manifest.

The checks need neither the ``qubex`` library nor QDash: the spec module imports only the plugin
SDK and the configuration tree layer, which the isolation check enforces.
"""

from __future__ import annotations

from qdash.plugin_sdk.testing import (
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_valid_plugin_spec,
)
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.plugin import PLUGIN

# The hardware library, the numerical stack, and the modules the worker imports on demand.
FORBIDDEN = ("qubex", "numpy", "scipy", "pint", "qdash_qubex.backend", "qdash_qubex.tasks")


def test_spec_is_valid() -> None:
    assert_valid_plugin_spec(PLUGIN)


def test_entry_point_stays_light() -> None:
    module = assert_plugin_entry_point_isolation(
        "qdash_qubex.plugin:PLUGIN", extra_forbidden_prefixes=FORBIDDEN
    )

    assert module.PLUGIN is PLUGIN


def test_manifest_conforms() -> None:
    [backend] = PLUGIN.backends

    assert backend.manifest is MANIFEST
    assert_manifest_conforms(MANIFEST, expected_name="qubex")
