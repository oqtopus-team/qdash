"""The API-side behavior of the ``qubex`` backend.

``qdash-qubex`` publishes :data:`MANIFEST` through its ``qdash.manifests`` entry point. The
API reads it without importing the backend adapter or the ``qubex`` library, so this module
imports only the configuration tree layer.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest
from qdash_qubex.config.mux_mapping import qubex_mux_mapping_errors
from qdash_qubex.config.paths import qubex_wiring_path, resolve_qubex_config_dir

MANIFEST: Final = BackendManifest(
    name="qubex",
    label="Qubex",
    config_tree=True,
    parameter_yaml_sync=True,
    session_readout_duration=True,
    source_dependencies=("qdash_qubex", "qubex", "qubecalib"),
    mux_mapping_validator=qubex_mux_mapping_errors,
    mux_layout_requirement=(
        "Qubex requires every qubit to be in a MUX, and MUX N to list qubits "
        "4N, 4N+1, 4N+2, 4N+3 in this order"
    ),
    config_tree_resolver=resolve_qubex_config_dir,
    wiring_path_resolver=qubex_wiring_path,
)
"""Manifest of the ``qubex`` backend: a Qubex configuration tree with params YAML sync."""

__all__ = ["MANIFEST"]
