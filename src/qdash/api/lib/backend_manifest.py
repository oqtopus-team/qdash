"""What the API may assume about the calibration backend a deployment runs on.

The API never imports a workflow backend, so it cannot ask one what it supports. This
module records, per backend name, the behavior that differs between backends on the API
side as a :class:`~qdash.plugin_sdk.BackendManifest` value: whether chips have a
configuration directory tree, how a new chip's directory is set up and its seed parameters
imported, whether a manual edit is written back to that tree's parameter YAML and
published to the config repository, whether the session takes the task's
``readout_duration``, which MUX layouts the backend can drive, which installed packages the
Agent may read, and the task catalog a plugin ships with its bundled tasks.

The lookup itself is ``qdash.common.plugins.manifests``, which the workflow reads too. This module
adds what the API needs around it: QDash's server services, since a manifest's callbacks run
plugin code that reaches them through ``qdash.plugin_sdk.get_services``, and the deployment's
default backend. A backend that publishes no manifest, such as a lab adapter enabled in
``plugins.yaml``, gets the defaults of ``BackendManifest``: its chips live only in MongoDB and no
Qubex assumption applies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.config.plugins import get_default_backend
from qdash.common.plugins import manifests
from qdash.common.plugins.manifests import clear_backend_manifest_cache, register_backend_manifest
from qdash.plugin_sdk import BackendManifest
from qdash.repository.plugin_services import ensure_server_services

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "BackendManifest",
    "chip_params_directory",
    "clear_backend_manifest_cache",
    "get_backend_manifest",
    "list_registered_backend_manifests",
    "register_backend_manifest",
]


def chip_params_directory(manifest: BackendManifest, config_base: Path, chip_id: str) -> Path:
    """Return ``chip_id``'s parameter directory under ``manifest``'s configuration tree.

    A backend with a ``seed_import`` capability places it through its
    ``params_dir_resolver``; any other backend uses ``<config_base>/<chip_id>/params``.
    ``chip_id`` must already be validated against path traversal.
    """
    if manifest.seed_import is not None:
        return manifest.seed_import.params_dir_resolver(config_base, chip_id)
    return config_base / chip_id / "params"


def list_registered_backend_manifests() -> dict[str, BackendManifest]:
    """Return the manifest of every known backend, keyed by backend name."""
    ensure_server_services()
    return manifests.list_registered_backend_manifests()


def get_backend_manifest(backend: str | None = None) -> BackendManifest:
    """Return the manifest of ``backend``, or of the deployment's default backend.

    A backend without a manifest from any source is database-only: no configuration tree, no
    YAML write-back, no session-wide ``readout_duration``, and no MUX layout rule.
    """
    ensure_server_services()
    return manifests.get_backend_manifest(backend or get_default_backend())
