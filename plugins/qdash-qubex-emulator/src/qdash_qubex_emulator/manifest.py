"""The API-side behavior of the ``qubex_emulator`` backend.

``qdash-qubex-emulator`` publishes :data:`MANIFEST` through its ``qdash.manifests`` entry point.
The API reads it without importing the backend adapter, the simulator, or the ``qubex``
library, so this module imports only the ``qdash_qubex`` configuration tree layer.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest
from qdash_qubex.config.paths import qubex_wiring_path, resolve_qubex_config_dir

MANIFEST: Final = BackendManifest(
    name="qubex_emulator",
    label="Qubex emulator",
    config_tree=True,
    session_readout_duration=True,
    source_dependencies=("qdash_qubex", "qdash_qubex_emulator"),
    config_tree_resolver=resolve_qubex_config_dir,
    wiring_path_resolver=qubex_wiring_path,
)
"""Manifest of the ``qubex_emulator`` backend.

The simulator reads the same Qubex configuration tree as hardware, but its results are never
written back to the tree or published, and it drives any MUX layout.
"""

__all__ = ["MANIFEST"]
